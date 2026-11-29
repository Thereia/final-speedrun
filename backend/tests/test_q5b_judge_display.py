"""Q5b：填空/简答「判完才给什么」——四个出口的同一张表。

施工单 `docs/archive/spec-q5b-judge-display.md` §1.1 那张表是全部断言来源：

| 题型 / 结论 | `correct_answer` | `explanation` | `judge_verdict` |
|---|---|---|---|
| 选择题 | 给 | 给（解析） | correct / incorrect |
| 填空/简答 · correct | 不给 | 不给 | correct |
| 填空/简答 · partial | 不给 | 不给 | partial |
| 填空/简答 · incorrect | 给 | 不给 | incorrect |
| 填空/简答 · 判卷失败 | 不给 | 不给 | null |

**分叉按 `judge_verdict`，不按 `is_correct`**：partial 落 `is_correct = false`，与
incorrect 同形，而展示上两者给的东西相反。

本文件的用例都走服务层（真库 + 打桩模型）；「刷新出口」那几条走 HTTP，因为响应模型
（Pydantic）也是契约的一部分——少一个字段，前端就只剩一个绿勾。
"""

from __future__ import annotations

import json
import threading
import uuid
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import text

from notebook_test_utils import (
    cleanup_user,
    db_available,
    fetch_all,
    headers_for,
    settle_judge,
    unique_user,
)
from services import quiz_judge_service as judge_module
from services.notebook_service import NotebookService
from services.quiz_set_service import QuizSetService

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not db_available(), reason="需要真实 PostgreSQL（judge_verdict 与作答历史都在库里）"
    ),
]

_FILL_REFERENCE = "短作业优先"
_SHORT_REFERENCE = (
    "1. 预测分析表每个格子只能填一条产生式\n"
    "2. FIRST 集有交集时格子会冲突\n"
    "3. 无法只看下一个符号决定候选"
)
_OPTIONS = ["先来先服务", "短作业优先", "响应比高者优先"]
_CHOICE_EXPLANATION = "SJF 的平均等待时间最小（题目给的都是同时到达）。"


# --------------------------------------------------------------------------
# 造数与替身
# --------------------------------------------------------------------------


async def _seed(db, *, count: int = 3) -> dict:
    """一本笔记本 + 一张套卡（create 只落一行 pending，不调 LLM）。"""
    user = unique_user("t_q5b")
    notebook_id = (
        await NotebookService(session_factory=db).create(user_id=user, title="判完才给")
    )["notebook_id"]
    created = await QuizSetService(session_factory=db).create(
        notebook_id=notebook_id,
        user_id=user,
        requested_count=count,
        quiz_types=["single_choice", "fill_blank", "short_answer"],
    )
    return {"user": user, "notebook_id": notebook_id, "set_id": created["id"]}


async def _add_quiz(
    db,
    *,
    set_id: str,
    slot: int,
    quiz_type: str,
    question: str = "进程调度里让平均等待时间最小的算法是？",
    correct_answer: str = _FILL_REFERENCE,
    options: list[str] | None = None,
    explanation: str | None = None,
) -> str:
    quiz_id = uuid.uuid4()
    async with db() as session:
        await session.execute(
            text(
                """
                INSERT INTO quizzes
                    (id, set_id, slot, question, correct_answer, options, quiz_type,
                     explanation, created_at, updated_at)
                VALUES (:id, :set_id, :slot, :q, :a, CAST(:options AS jsonb), :quiz_type,
                        :explanation, now(), now())
                """
            ),
            {
                "id": quiz_id,
                "set_id": uuid.UUID(set_id),
                "slot": slot,
                "q": question,
                "a": correct_answer,
                "options": json.dumps(options, ensure_ascii=False) if options else None,
                "quiz_type": quiz_type,
                "explanation": explanation,
            },
        )
        await session.commit()
    return str(quiz_id)


class _StubJudge:
    """判卷模型替身：回一段固定正文，记下被调了几次。"""

    def __init__(self, reply) -> None:
        self.reply = reply
        self.calls = 0
        self._lock = threading.Lock()

    def text_with_finish_reason(
        self, messages, *, session_id=None, temperature=None, max_tokens=None,
        deadline_at=None, stage=None
    ):
        with self._lock:
            self.calls += 1
            reply = self.reply
        if isinstance(reply, BaseException):
            raise reply
        return reply, "stop"


def _verdict_json(
    verdict: str, covered=(), missing=(), reason: str = "说明", *,
    user_value=None, reference_value=None,
) -> str:
    return json.dumps(
        {
            "verdict": verdict,
            "user_value": user_value,
            "reference_value": reference_value,
            "covered": list(covered),
            "missing": list(missing),
            "reason": reason,
        },
        ensure_ascii=False,
    )


def _use(monkeypatch, stub) -> None:
    monkeypatch.setattr(judge_module, "get_chat_client", lambda: stub)


@asynccontextmanager
async def _client(monkeypatch, db, tmp_path):
    """进程内 ASGI 客户端：服务单例都接到这个测试库上（见 notebook_test_utils）。"""
    from notebook_test_utils import make_client

    async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
        yield client


async def _submit(
    client,
    seed: dict,
    quiz_id: str,
    answer: str,
    *,
    option_index: int | None = None,
    quiz_type: str = "material_quiz",
):
    """提交一次作答，并**等后台判卷落地**（Q5c：提交不再等判卷）。

    `settle_judge()` 是 `drain_judge_tasks()`：确定性等待，不轮询。选择题当场判完，
    等与不等结果一样；填空 / 简答的结论由后台任务写库，之后的详情 / 历史读到的
    就是它。响应体本身仍是提交那一刻的快照（要判卷的题在那里是 `pending`）。
    """
    body: dict = {"user_answer": answer, "time_spent_seconds": 3}
    if option_index is not None:
        body["option_index"] = option_index
    resp = await client.post(
        f"/api/notebooks/{seed['notebook_id']}/quizzes/{quiz_id}/submit",
        json=body,
        params={"quiz_type": quiz_type},
        headers=headers_for(seed["user"]),
    )
    await settle_judge()
    return resp


async def _submit_and_settle(
    client,
    seed: dict,
    quiz_id: str,
    answer: str,
    *,
    option_index: int | None = None,
    quiz_type: str = "material_quiz",
) -> dict:
    """提交 → 等判卷落地 → 用**详情**（刷新后用户看到的那个出口）拼回一份结论。

    Q5c 之后提交响应里只有 `judge_status='pending'`，判卷结论的出口是详情的
    `latest_attempt`（外加题目自己的 `explanation`）。这里把它拼成与老提交响应同形
    的 dict，所以下面那些断言**内容一字没改**，只是换了取证的那个出口——而且这个
    出口才是用户刷新后真正读到的东西。
    """
    resp = await _submit(
        client,
        seed,
        quiz_id,
        answer,
        option_index=option_index,
        quiz_type=quiz_type,
    )
    assert resp.status_code == 200, resp.text
    detail = await client.get(
        f"/api/quiz-sets/{seed['set_id']}", headers=headers_for(seed["user"])
    )
    assert detail.status_code == 200, detail.text
    item = next(q for q in detail.json()["quizzes"] if q["id"] == quiz_id)
    return {**(item["latest_attempt"] or {}), "quiz": {"explanation": item["explanation"]}}


async def _history_rows(db, user: str) -> list[dict]:
    return await fetch_all(
        db,
        "SELECT user_answer, is_correct, judge_status, judge_verdict, judge_reason"
        " FROM user_quiz_history WHERE user_id = :uid ORDER BY attempt_number",
        {"uid": user},
    )


# --------------------------------------------------------------------------
# §6.1 #1a / #1b 选择题：永远给答案 + 解析（判对判错都一样）
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_choice_correct_shows_answer_and_explanation(db, monkeypatch, tmp_path):
    """#1a：选择题判对 → 答案与解析都给，`judge_verdict='correct'`，模型一次不调。"""
    seed = await _seed(db)
    quiz_id = await _add_quiz(
        db, set_id=seed["set_id"], slot=0, quiz_type="single_choice",
        correct_answer=_FILL_REFERENCE, options=_OPTIONS, explanation=_CHOICE_EXPLANATION,
    )
    stub = _StubJudge(_verdict_json("incorrect", [], [], "不该被调到"))
    _use(monkeypatch, stub)
    try:
        async with _client(monkeypatch, db, tmp_path) as client:
            resp = await _submit(client, seed, quiz_id, "短作业优先", option_index=1)

        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["is_correct"] is True
        assert body["judge_verdict"] == "correct"
        assert body["correct_answer"] == _FILL_REFERENCE
        assert body["quiz"]["explanation"] == _CHOICE_EXPLANATION
        assert stub.calls == 0, "选择题有标准答案，不该买一次模型调用"
    finally:
        await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_choice_wrong_pick_shows_answer_and_explanation(db, monkeypatch, tmp_path):
    """#1b：选择题判错 → 答案与解析照给（与填空的两档相反）。

    判的是「选中的那个选项文字」这条老路；`option_index` 那条在
    `test_q5b_option_index.py` 里单独钉（#13–#19）。
    """
    seed = await _seed(db)
    quiz_id = await _add_quiz(
        db, set_id=seed["set_id"], slot=0, quiz_type="single_choice",
        correct_answer=_FILL_REFERENCE, options=_OPTIONS, explanation=_CHOICE_EXPLANATION,
    )
    try:
        async with _client(monkeypatch, db, tmp_path) as client:
            right = await _submit(client, seed, quiz_id, _OPTIONS[1])
            wrong = await _submit(client, seed, quiz_id, _OPTIONS[0])

        assert right.json()["is_correct"] is True, right.text
        assert right.json()["judge_verdict"] == "correct"
        assert right.json()["correct_answer"] == _FILL_REFERENCE

        body = wrong.json()
        assert body["is_correct"] is False, wrong.text
        assert body["judge_verdict"] == "incorrect"
        # 选择题永远给答案 + 解析（与填空那两档相反）
        assert body["correct_answer"] == _FILL_REFERENCE
        assert body["quiz"]["explanation"] == _CHOICE_EXPLANATION
    finally:
        await cleanup_user(db, seed["user"])


# --------------------------------------------------------------------------
# §6.1 #2 / #3 / #4 填空：判对不给、判错给、partial 不给
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fill_correct_hides_the_reference(db, monkeypatch, tmp_path):
    """#2：填空判对 → `correct_answer` / `explanation` 都是 null，评价照给。"""
    seed = await _seed(db)
    quiz_id = await _add_quiz(
        db, set_id=seed["set_id"], slot=0, quiz_type="fill_blank",
        explanation="出题时的评分要点：SJF 让平均等待时间最小。",
    )
    _use(monkeypatch, _StubJudge(_verdict_json("correct", ["短作业优先"], [], "答到了")))
    try:
        async with _client(monkeypatch, db, tmp_path) as client:
            body = await _submit_and_settle(client, seed, quiz_id, "短进程优先")

        assert body["judge_verdict"] == "correct"
        assert body["is_correct"] is True
        assert body["correct_answer"] is None
        assert body["quiz"]["explanation"] is None
        assert body["judge_reason"] == "答到了"
        rows = await _history_rows(db, seed["user"])
        assert rows[0]["judge_verdict"] == "correct"
    finally:
        await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_fill_incorrect_shows_the_reference(db, monkeypatch, tmp_path):
    """#3：填空判错 → `correct_answer` 非空、`explanation` 仍是 null。"""
    seed = await _seed(db)
    quiz_id = await _add_quiz(
        db, set_id=seed["set_id"], slot=0, quiz_type="fill_blank",
        explanation="出题时的评分要点：SJF。",
    )
    _use(
        monkeypatch,
        _StubJudge(_verdict_json("incorrect", [], ["短作业优先"], "答的是响应时间，那是另一个概念")),
    )
    try:
        async with _client(monkeypatch, db, tmp_path) as client:
            body = await _submit_and_settle(client, seed, quiz_id, "响应时间")

        assert body["judge_verdict"] == "incorrect"
        assert body["is_correct"] is False
        assert body["correct_answer"] == _FILL_REFERENCE
        assert body["quiz"]["explanation"] is None
        assert "响应时间" in body["judge_reason"]
    finally:
        await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_fill_partial_hides_the_reference_but_names_what_is_missing(
    db, monkeypatch, tmp_path
):
    """#4：partial → 不给答案，`judge_reason` 里说清缺哪条要点。"""
    seed = await _seed(db)
    quiz_id = await _add_quiz(
        db, set_id=seed["set_id"], slot=0, quiz_type="fill_blank",
        question="LL(1) 为什么要求 FIRST 集不相交？", correct_answer=_SHORT_REFERENCE,
    )
    _use(
        monkeypatch,
        _StubJudge(
            _verdict_json(
                "partial",
                ["预测分析表每格子只能一条"],
                ["FIRST 集有交集时格子会冲突", "无法只看下一个符号决定候选"],
                "只答了结论",
            )
        ),
    )
    try:
        async with _client(monkeypatch, db, tmp_path) as client:
            body = await _submit_and_settle(
                client, seed, quiz_id, "因为预测分析表每个格子只能填一条产生式"
            )

        assert body["judge_verdict"] == "partial"
        assert body["is_correct"] is False
        # partial 与判对同一口径：不给参考答案
        assert body["correct_answer"] is None
        assert body["quiz"]["explanation"] is None
        reason = body["judge_reason"] or ""
        assert "部分正确" in reason
        assert "FIRST 集有交集时格子会冲突" in reason
    finally:
        await cleanup_user(db, seed["user"])


# --------------------------------------------------------------------------
# §6.1 #5 简答：与填空同一张表
# --------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("verdict", "reason", "expects_answer"),
    [
        ("correct", "都答到了", False),
        ("partial", "只答了结论", False),
        ("incorrect", "把 LR(0) 和 LL(1) 搞混了", True),
    ],
)
async def test_short_answer_follows_the_same_table(
    db, monkeypatch, tmp_path, verdict, reason, expects_answer
):
    """#5：简答的 correct / partial / incorrect 与填空逐条同形。"""
    seed = await _seed(db)
    quiz_id = await _add_quiz(
        db, set_id=seed["set_id"], slot=0, quiz_type="short_answer",
        question="LL(1) 为什么要求 FIRST 集不相交？", correct_answer=_SHORT_REFERENCE,
        explanation="出题时的评分要点。",
    )
    _use(
        monkeypatch,
        _StubJudge(
            _verdict_json(verdict, ["要点1"], ["要点2"] if verdict != "correct" else [], reason)
        ),
    )
    try:
        async with _client(monkeypatch, db, tmp_path) as client:
            body = await _submit_and_settle(client, seed, quiz_id, "写了点东西")

        assert body["judge_verdict"] == verdict
        assert body["judge_reason"]
        assert body["quiz"]["explanation"] is None
        if expects_answer:
            assert body["correct_answer"] == _SHORT_REFERENCE
        else:
            assert body["correct_answer"] is None
    finally:
        await cleanup_user(db, seed["user"])


# --------------------------------------------------------------------------
# §6.1 #6 判卷失败：三样全 None，理由提示可重判
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_judge_failure_gives_nothing_but_a_retry_hint(db, monkeypatch, tmp_path):
    """#6：`correct_answer` / `explanation` / `judge_verdict` 全 None。

    出口是**详情**（Q5c）：判卷失败的行现在会出现在详情里（`judge_status='failed'`，
    界面画灰的「判卷失败」+「重判」），正是用户刷新后看到的那份。
    """
    seed = await _seed(db)
    quiz_id = await _add_quiz(
        db, set_id=seed["set_id"], slot=0, quiz_type="fill_blank",
        explanation="出题时的评分要点。",
    )
    _use(monkeypatch, _StubJudge(RuntimeError("模型挂了")))
    try:
        async with _client(monkeypatch, db, tmp_path) as client:
            body = await _submit_and_settle(client, seed, quiz_id, "短作业优先")

        assert body["judge_status"] == "failed"
        assert body["is_correct"] is None
        assert body["judge_verdict"] is None
        assert body["correct_answer"] is None
        assert body["quiz"]["explanation"] is None
        assert "重判" in (body["judge_reason"] or "")
    finally:
        await cleanup_user(db, seed["user"])


# --------------------------------------------------------------------------
# §6.1 #7 数值核对行不进判对 / partial
# --------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("verdict", "expects_numeric_line"),
    [("correct", False), ("partial", False), ("incorrect", True)],
)
async def test_numeric_check_line_only_on_incorrect(
    db, monkeypatch, tmp_path, verdict, expects_numeric_line
):
    """#7：判对 / partial 时理由里没有「数值核对」，判错时才有。

    那行会写出「作答 12.5 / 参考答案 12.5」——判对 / partial 时它等于把参考答案
    念了一遍，与「判对不给答案」正面冲突（施工单 §2.3）。
    """
    seed = await _seed(db)
    quiz_id = await _add_quiz(
        db, set_id=seed["set_id"], slot=0, quiz_type="fill_blank",
        question="该作业的平均周转时间是多少？", correct_answer="12.5",
    )
    _use(
        monkeypatch,
        _StubJudge(
            _verdict_json(
                verdict, ["12.5"], [] if verdict == "correct" else ["单位"],
                "13 与 12.5 不相等" if verdict == "incorrect" else "同一个值",
                user_value="13" if verdict == "incorrect" else "12.5",
                reference_value="12.5",
            )
        ),
    )
    try:
        async with _client(monkeypatch, db, tmp_path) as client:
            body = await _submit_and_settle(client, seed, quiz_id, "13")

        reason = body["judge_reason"] or ""
        assert ("数值核对" in reason) is expects_numeric_line, reason
    finally:
        await cleanup_user(db, seed["user"])


# --------------------------------------------------------------------------
# §6.2 #10 答题历史列表分叉
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_history_list_forks_the_reference_by_verdict(db, monkeypatch, tmp_path):
    """#10：`/user/quiz-history` 里判对的填空不给答案，判错的给。

    这一条冲的是「历史页无条件回 `correct_answer`」：那一列在库里存着判卷用的参考
    答案，读侧不按 verdict 分叉，判对的题就在历史页上被念了出来。
    """
    seed = await _seed(db)
    right_quiz = await _add_quiz(
        db, set_id=seed["set_id"], slot=0, quiz_type="fill_blank", question="判对的那题",
    )
    wrong_quiz = await _add_quiz(
        db, set_id=seed["set_id"], slot=1, quiz_type="fill_blank", question="判错的那题",
    )
    try:
        async with _client(monkeypatch, db, tmp_path) as client:
            _use(monkeypatch, _StubJudge(_verdict_json("correct", ["短作业优先"], [], "答到了")))
            assert (await _submit(client, seed, right_quiz, "短作业优先")).status_code == 200
            _use(monkeypatch, _StubJudge(_verdict_json("incorrect", [], ["短作业优先"], "不对")))
            assert (await _submit(client, seed, wrong_quiz, "响应时间")).status_code == 200

            resp = await client.get(
                "/api/user/quiz-history", headers=headers_for(seed["user"])
            )

        assert resp.status_code == 200, resp.text
        items = {item["quiz_id"]: item for item in resp.json()["history"]}
        assert items[right_quiz]["judge_verdict"] == "correct"
        assert items[right_quiz]["correct_answer"] is None
        assert items[wrong_quiz]["judge_verdict"] == "incorrect"
        assert items[wrong_quiz]["correct_answer"] == _FILL_REFERENCE
    finally:
        await cleanup_user(db, seed["user"])


# --------------------------------------------------------------------------
# §6.2 刷新出口
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_detail_latest_attempt_carries_the_judge_triplet(db, monkeypatch, tmp_path):
    """#8：判对后刷新，`latest_attempt` 里必须有评价与三档。

    冲的是「详情 SELECT 根本没取 judge_reason」：前端 `api/quiz-sets.ts` 已经在读它，
    后端不给，刷新后判对的题就只剩一个绿勾，连一句评价都没有。
    """
    seed = await _seed(db)
    quiz_id = await _add_quiz(db, set_id=seed["set_id"], slot=0, quiz_type="fill_blank")
    _use(monkeypatch, _StubJudge(_verdict_json("correct", ["短作业优先"], [], "答到了")))
    try:
        async with _client(monkeypatch, db, tmp_path) as client:
            assert (await _submit(client, seed, quiz_id, "短作业优先")).status_code == 200
            resp = await client.get(
                f"/api/quiz-sets/{seed['set_id']}", headers=headers_for(seed["user"])
            )

        assert resp.status_code == 200, resp.text
        quiz = next(item for item in resp.json()["quizzes"] if item["id"] == quiz_id)
        attempt = quiz["latest_attempt"]
        assert attempt["is_correct"] is True
        assert attempt["judge_status"] == "done"
        assert attempt["judge_verdict"] == "correct"
        assert attempt["judge_reason"] == "答到了"
        # 判对不给参考答案：详情出口与提交响应同一张表
        assert attempt["correct_answer"] is None
    finally:
        await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_detail_explanation_is_only_for_choice_questions(db, monkeypatch, tmp_path):
    """#9：答过一道填空 → 详情里 `quiz.explanation` 仍是 null；选择题才给。

    填空的 `quizzes.explanation` 是**出题时的评分要点**，答过就贴回页面等于泄题
    （它和「解析」不是一个东西）。
    """
    seed = await _seed(db)
    fill_quiz = await _add_quiz(
        db, set_id=seed["set_id"], slot=0, quiz_type="fill_blank",
        explanation="出题时的评分要点：SJF 让平均等待时间最小。",
    )
    choice_quiz = await _add_quiz(
        db, set_id=seed["set_id"], slot=1, quiz_type="single_choice",
        correct_answer=_FILL_REFERENCE, options=_OPTIONS, explanation=_CHOICE_EXPLANATION,
    )
    _use(monkeypatch, _StubJudge(_verdict_json("correct", ["短作业优先"], [], "答到了")))
    try:
        async with _client(monkeypatch, db, tmp_path) as client:
            assert (await _submit(client, seed, fill_quiz, "短作业优先")).status_code == 200
            assert (await _submit(client, seed, choice_quiz, _OPTIONS[1])).status_code == 200
            resp = await client.get(
                f"/api/quiz-sets/{seed['set_id']}", headers=headers_for(seed["user"])
            )

        assert resp.status_code == 200, resp.text
        quizzes = {item["id"]: item for item in resp.json()["quizzes"]}
        assert quizzes[fill_quiz]["latest_attempt"] is not None
        assert quizzes[fill_quiz]["explanation"] is None
        assert quizzes[choice_quiz]["explanation"] == _CHOICE_EXPLANATION
    finally:
        await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_partial_attempt_hides_the_reference_after_refresh(db, monkeypatch, tmp_path):
    """#11：partial 的作答刷新后 `latest_attempt.correct_answer` 仍是 null。

    partial 是「没答全」，参考答案里那些他没答到的要点正是答案本身；刷新一下就
    露出来，等于「先不给、再给」。
    """
    seed = await _seed(db)
    quiz_id = await _add_quiz(
        db, set_id=seed["set_id"], slot=0, quiz_type="short_answer",
        question="LL(1) 为什么要求 FIRST 集不相交？", correct_answer=_SHORT_REFERENCE,
    )
    _use(
        monkeypatch,
        _StubJudge(
            _verdict_json(
                "partial", ["预测分析表每格子只能一条"], ["FIRST 集有交集时格子会冲突"],
                "只答了结论",
            )
        ),
    )
    try:
        async with _client(monkeypatch, db, tmp_path) as client:
            assert (await _submit(client, seed, quiz_id, "因为表格每个格子只能填一条")).status_code == 200
            resp = await client.get(
                f"/api/quiz-sets/{seed['set_id']}", headers=headers_for(seed["user"])
            )

        quiz = next(item for item in resp.json()["quizzes"] if item["id"] == quiz_id)
        attempt = quiz["latest_attempt"]
        assert attempt["judge_verdict"] == "partial"
        assert attempt["correct_answer"] is None
        assert "部分正确" in (attempt["judge_reason"] or "")
    finally:
        await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_regrade_from_failed_to_incorrect_returns_the_answer(db, monkeypatch, tmp_path):
    """#12：判卷失败 → 重判成判错，响应里必须带答案、三档与理由。

    这是最该给答案的那条路径：用户第一次没判出来，第二次被判错，界面得能画出
    「正确答案是什么」。老响应只有三个字段，前端渲染不出答案。
    """
    seed = await _seed(db)
    quiz_id = await _add_quiz(
        db, set_id=seed["set_id"], slot=0, quiz_type="fill_blank",
        question="该作业的平均周转时间是多少？", correct_answer=_FILL_REFERENCE,
    )
    try:
        _use(monkeypatch, _StubJudge(RuntimeError("模型挂了")))
        async with _client(monkeypatch, db, tmp_path) as client:
            first = await _submit_and_settle(client, seed, quiz_id, "响应时间")
            assert first["judge_status"] == "failed"

            _use(
                monkeypatch,
                _StubJudge(_verdict_json("incorrect", [], ["短作业优先"], "答的是响应时间")),
            )
            resp = await client.post(
                f"/api/quiz-sets/{seed['set_id']}/quizzes/{quiz_id}/regrade",
                headers=headers_for(seed["user"]),
            )

        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["judge_status"] == "done"
        assert body["judge_verdict"] == "incorrect"
        assert body["is_correct"] is False
        assert body["correct_answer"] == _FILL_REFERENCE
        assert "响应时间" in body["judge_reason"]
    finally:
        await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_partial_answer_can_be_regraded(db, monkeypatch, tmp_path):
    """§3.1：partial 判完不该锁死——它是「没答全」，用户可能想再判一次。

    准入条件从「只认 `failed`」放开到「`failed` 或 `partial`」。
    """
    seed = await _seed(db)
    quiz_id = await _add_quiz(
        db, set_id=seed["set_id"], slot=0, quiz_type="short_answer",
        question="LL(1) 为什么要求 FIRST 集不相交？", correct_answer=_SHORT_REFERENCE,
    )
    try:
        _use(
            monkeypatch,
            _StubJudge(
                _verdict_json("partial", ["预测分析表每格子只能一条"], ["FIRST 集有交集"], "只答了结论")
            ),
        )
        async with _client(monkeypatch, db, tmp_path) as client:
            first = await _submit_and_settle(
                client, seed, quiz_id, "因为表格每个格子只能填一条"
            )
            assert first["judge_verdict"] == "partial"

            _use(monkeypatch, _StubJudge(_verdict_json("correct", ["要点"], [], "这次答全了")))
            resp = await client.post(
                f"/api/quiz-sets/{seed['set_id']}/quizzes/{quiz_id}/regrade",
                headers=headers_for(seed["user"]),
            )

        assert resp.status_code == 200, resp.text
        assert resp.json()["judge_verdict"] == "correct"
        assert resp.json()["correct_answer"] is None
    finally:
        await cleanup_user(db, seed["user"])
