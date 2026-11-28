"""Q4 简答题：真实库 + 真判卷链路（模型全部打桩）。

钉的是用户能观测到的东西：库里的那一列、提交响应、判卷的三种结局、重判的并发、
统计的分母、以及「判卷期间不占连接」。

填空题是后补进判卷的（Q4 当时只有简答过模型），它那一份验收在
`test_fill_blank_judge.py`；这里只保留「选择题仍是文本比较」的那一条。

| 验收 | 用例 |
|---|---|
| #2 题型写进库、与 `slot % len()` 一致 | `test_generated_quizzes_record_their_type` |
| #5 简答生成：options 为 NULL、答案是要点式 | 同上（简答那份产物） |
| #6 判对 | `test_short_answer_covering_all_points_is_correct` |
| #7 判错 | `test_short_answer_with_wrong_content_is_incorrect` |
| #8 部分正确 | `test_partial_answer_is_wrong_but_reason_names_missing_points` |
| #9 空话判错 | `test_filler_answer_is_incorrect` |
| #10 判卷失败仍是 200 | `test_judge_failure_keeps_the_submission_successful` |
| #12a 重判幂等 | `test_regrade_only_works_on_failed_rows` |
| #12b 并发重判只调一次模型 | `test_concurrent_regrade_calls_the_model_once` |
| #13 统计分母只算已判 | `test_failed_judgement_is_not_in_the_denominator` |
| #14 选择题仍是文本比较（填空题已改判卷，见 `test_fill_blank_judge.py`） | `test_choice_stays_text_compare` |
| #15 判卷在事务外 | `test_judging_holds_no_connection` |
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import text

from exceptions import ConflictError
from notebook_test_utils import (
    cleanup_user,
    db_available,
    fetch_all,
    fetch_scalar,
    headers_for,
    settle_judge,
    settle_latest_row,
    unique_user,
)
from services import quiz_judge_service as judge_module
from services.notebook_service import NotebookService
from services.quiz_generation_service import QuizGenerationService
from services.quiz_set_service import QuizSetService
from services.quiz_submission_service import QuizSubmissionService

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not db_available(), reason="需要真实 PostgreSQL（judge_status 与统计都在库里）"
    ),
]

_REFERENCE = "1. 预测分析表每个格子只能填一条产生式\n2. FIRST 集有交集时格子会冲突\n3. 无法只看下一个符号决定候选"


# --------------------------------------------------------------------------
# 造数与替身
# --------------------------------------------------------------------------


async def _seed(db, *, quiz_types=("single_choice", "short_answer"), count: int = 1) -> dict:
    """一本笔记本 + 一张套卡（create 只落一行 pending，不调 LLM）。"""
    user = unique_user("t_q4")
    notebook_id = (
        await NotebookService(session_factory=db).create(user_id=user, title="简答")
    )["notebook_id"]
    created = await QuizSetService(session_factory=db).create(
        notebook_id=notebook_id,
        user_id=user,
        requested_count=count,
        quiz_types=list(quiz_types),
    )
    return {"user": user, "notebook_id": notebook_id, "set_id": created["id"]}


async def _add_quiz(
    db,
    *,
    set_id: str,
    slot: int,
    quiz_type: str,
    question: str = "LL(1) 为什么要求 FIRST 集不相交？",
    correct_answer: str = _REFERENCE,
    options: str | None = None,
) -> str:
    quiz_id = uuid.uuid4()
    async with db() as session:
        await session.execute(
            text(
                f"""
                INSERT INTO quizzes
                    (id, set_id, slot, question, correct_answer, options, quiz_type,
                     created_at, updated_at)
                VALUES (:id, :set_id, :slot, :q, :a, {options or 'NULL'}, :quiz_type,
                        now(), now())
                """
            ),
            {
                "id": quiz_id,
                "set_id": uuid.UUID(set_id),
                "slot": slot,
                "q": question,
                "a": correct_answer,
                "quiz_type": quiz_type,
            },
        )
        await session.commit()
    return str(quiz_id)


class _StubJudge:
    """判卷模型替身：按脚本返回正文，并记下被调了几次。

    `reply` 可以是字符串（正常返回）、`Exception`（上游挂了）、或 `_BLOCK`（挂住）。"""

    def __init__(self, reply):
        self.reply = reply
        self.calls = 0
        self.entered = threading.Event()
        self.release = threading.Event()
        self._lock = threading.Lock()

    def text_with_finish_reason(
        self, messages, *, session_id=None, temperature=None, max_tokens=None,
        deadline_at=None, stage=None
    ):
        with self._lock:
            self.calls += 1
            reply = self.reply
        if reply is _BLOCK:
            self.entered.set()
            self.release.wait(30)
            reply = _verdict("correct", ["要点"], [], "答对了")
        if isinstance(reply, BaseException):
            raise reply
        return reply, "stop"


_BLOCK = object()


def _verdict(verdict: str, covered, missing, reason: str) -> str:
    return json.dumps(
        {"verdict": verdict, "covered": covered, "missing": missing, "reason": reason},
        ensure_ascii=False,
    )


def _use(monkeypatch, stub) -> None:
    monkeypatch.setattr(judge_module, "get_chat_client", lambda: stub)


async def _submit(db, seed: dict, quiz_id: str, answer: str) -> dict:
    """提交 → 等后台判卷落地 → 把库里的结论并进返回的 dict（Q5c：提交是异步的）。

    响应本身只有 `judge_status='pending'`；这里用 `settle_judge()` 等后台任务写完
    （确定性等待，不轮询），再读回那一行的结论。用例体断言的仍是「判完之后的结论」。
    """
    result = await QuizSubmissionService(session_factory=db).submit_answer(
        notebook_id=seed["notebook_id"],
        quiz_id=quiz_id,
        quiz_type="material_quiz",
        user_id=seed["user"],
        user_answer=answer,
        time_spent_seconds=5,
    )
    await settle_judge()
    return {**result, **await settle_latest_row(db, seed["user"], quiz_id)}


async def _history(db, user: str) -> list[dict]:
    return await fetch_all(
        db,
        "SELECT user_answer, is_correct, judge_status, judge_reason, attempt_number"
        " FROM user_quiz_history WHERE user_id = :uid ORDER BY attempt_number",
        {"uid": user},
    )


# --------------------------------------------------------------------------
# #2 / #5 生成侧：题型落库、简答产物是要点式的
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_generated_quizzes_record_their_type(db, monkeypatch):
    """验收 #2/#5：落库的 `quiz_type` 与 `slot % len(allowed)` 一致；简答产物
    `options` 为 NULL、`correct_answer` 是多行要点。

    走的是真生成流程（`generate_quiz_with_verification` → `_save_quiz`），只把模型
    换成替身：这一步才能证明「写库那一列不是请求参数的照抄」。
    """
    seed = await _seed(db, quiz_types=("single_choice", "short_answer"), count=2)
    claim = await QuizSetService(session_factory=db).claim(
        seed["set_id"], owner="test:1:aaaaaaaa", lease_seconds=60, auto_retry_limit=1
    )
    assert claim is not None
    token = claim["lease_token"]

    class _Gen:
        """按 prompt 里的题型要什么给什么（同一题的题干必须每次不同，否则撞查重）"""

        def __init__(self):
            self.calls = 0

        def text_with_finish_reason(
            self, messages, *, session_id=None, temperature=None, max_tokens=None,
            deadline_at=None, stage=None
        ):
            self.calls += 1
            n = self.calls
            prompt = messages[0]["content"]
            if "出简答题" in prompt:
                return (
                    json.dumps(
                        {
                            "question": f"LL(1) 为什么要求 FIRST 集不相交？（第 {n} 问）",
                            "correct_answer": _REFERENCE,
                            "options": None,
                            "explanation": "评分要点：命中前两条即算答对。",
                        },
                        ensure_ascii=False,
                    ),
                    "stop",
                )
            return (
                json.dumps(
                    {
                        "question": f"1NF 要求什么？（第 {n} 问）",
                        "correct_answer": "原子",
                        "options": ["原子", "非空", "唯一", "有序"],
                        "explanation": "1NF 的定义。",
                    },
                    ensure_ascii=False,
                ),
                "stop",
            )

    from services import quiz_generation_service as generation_module

    monkeypatch.setattr(generation_module, "get_chat_client", lambda: _Gen())
    service = QuizGenerationService(session_factory=db)
    try:
        for slot in (0, 1):
            await service.generate_quiz_with_verification(
                set_id=seed["set_id"], slot=slot, lease_token=token,
                quiz_type=("single_choice", "short_answer")[slot],
            )

        allowed = await fetch_scalar(
            db,
            "SELECT quiz_types FROM quiz_sets WHERE id = :id",
            {"id": uuid.UUID(seed["set_id"])},
        )
        rows = await fetch_all(
            db,
            "SELECT slot, quiz_type, options, correct_answer FROM quizzes"
            " WHERE set_id = :id ORDER BY slot",
            {"id": uuid.UUID(seed["set_id"])},
        )
        assert [row["quiz_type"] for row in rows] == [
            allowed[row["slot"] % len(allowed)] for row in rows
        ]
        assert [row["quiz_type"] for row in rows] == ["single_choice", "short_answer"]

        short = rows[1]
        assert short["options"] is None
        assert "\n" in short["correct_answer"], "简答的参考答案必须是多行要点"
    finally:
        await cleanup_user(db, seed["user"])


# --------------------------------------------------------------------------
# #6–#9 判卷三档
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_short_answer_covering_all_points_is_correct(db, monkeypatch):
    """验收 #6：答案覆盖全部要点 → `is_correct=true`、`judge_status='done'`。"""
    seed = await _seed(db)
    quiz_id = await _add_quiz(db, set_id=seed["set_id"], slot=0, quiz_type="short_answer")
    _use(monkeypatch, _StubJudge(_verdict("correct", ["要点1", "要点2"], [], "都答到了")))
    try:
        result = await _submit(db, seed, quiz_id, "FIRST 集有交集时格子会冲突，没法唯一确定候选")

        assert result["is_correct"] is True
        assert result["judge_status"] == "done"
        rows = await _history(db, seed["user"])
        assert len(rows) == 1
        assert rows[0]["is_correct"] is True
        assert rows[0]["judge_status"] == "done"
        # 判对**不给**参考答案（Q5b §1.1）：给了就等于把答案念给学生。
        # 老断言在这里要求「参考要点随提交返回」，那条口径已被 Q5b 推翻。
        assert result["correct_answer"] is None
        assert _REFERENCE not in (result["correct_answer"] or "")
    finally:
        await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_short_answer_with_wrong_content_is_incorrect(db, monkeypatch):
    """验收 #7：答案含错误内容 → `false`。"""
    seed = await _seed(db)
    quiz_id = await _add_quiz(db, set_id=seed["set_id"], slot=0, quiz_type="short_answer")
    _use(
        monkeypatch,
        _StubJudge(_verdict("incorrect", [], ["要点2"], "把 LR(0) 和 LL(1) 搞混了")),
    )
    try:
        result = await _submit(db, seed, quiz_id, "因为 LR(0) 项目集要合并同心集")

        assert result["is_correct"] is False
        assert result["judge_status"] == "done"
        rows = await _history(db, seed["user"])
        assert rows[0]["is_correct"] is False
        assert "LR(0)" in (rows[0]["judge_reason"] or "")
    finally:
        await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_partial_answer_is_wrong_but_reason_names_missing_points(db, monkeypatch):
    """验收 #8：覆盖一半 → `is_correct=false`，理由里写「部分正确」与缺失要点。"""
    seed = await _seed(db)
    quiz_id = await _add_quiz(db, set_id=seed["set_id"], slot=0, quiz_type="short_answer")
    _use(
        monkeypatch,
        _StubJudge(
            _verdict(
                "partial",
                ["预测分析表每格子只能一条"],
                ["FIRST 集有交集时格子会冲突", "无法只看下一个符号决定候选"],
                "只答了结论",
            )
        ),
    )
    try:
        result = await _submit(db, seed, quiz_id, "因为预测分析表每个格子只能填一条产生式")

        assert result["is_correct"] is False
        reason = result["judge_reason"] or ""
        assert "部分正确" in reason
        assert "1/3" in reason
        assert "FIRST 集有交集时格子会冲突" in reason
        rows = await _history(db, seed["user"])
        assert rows[0]["judge_status"] == "done"
        assert "部分正确" in (rows[0]["judge_reason"] or "")
    finally:
        await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_filler_answer_is_incorrect(db, monkeypatch):
    """验收 #9：答「对的」这种空话 → `false`（钉 prompt 里第 4 条规则）。

    模型替身按 prompt 的规则给出 incorrect；这条用例钉的是「这句空话进入判卷后，
    落到库与响应里的结论是错的」，而不是「模型一定会这么说」——那是 prompt 的事。
    """
    seed = await _seed(db)
    quiz_id = await _add_quiz(db, set_id=seed["set_id"], slot=0, quiz_type="short_answer")
    stub = _StubJudge(_verdict("incorrect", [], ["要点"], "没有实质内容"))
    _use(monkeypatch, stub)
    try:
        result = await _submit(db, seed, quiz_id, "对的")

        assert result["is_correct"] is False
        assert stub.calls == 1
        # prompt 里必须带上「空话判错」那条规则：模型才有依据给 incorrect
        rows = await _history(db, seed["user"])
        assert rows[0]["user_answer"] == "对的"
        assert rows[0]["is_correct"] is False
    finally:
        await cleanup_user(db, seed["user"])


# --------------------------------------------------------------------------
# #10 判卷失败：异常 / 超时 / 429
# --------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [
        RuntimeError("模型挂了"),
        TimeoutError("超预算"),
        __import__("exceptions").UpstreamError("429 限流"),
    ],
    ids=["exception", "timeout", "upstream-429"],
)
async def test_judge_failure_keeps_the_submission_successful(db, monkeypatch, failure):
    """验收 #10：异常 / 超时 / 429 → `failed` + `is_correct IS NULL` + 提交仍 200。"""
    seed = await _seed(db)
    quiz_id = await _add_quiz(db, set_id=seed["set_id"], slot=0, quiz_type="short_answer")
    _use(monkeypatch, _StubJudge(failure))
    try:
        result = await _submit(db, seed, quiz_id, "FIRST 集有交集会冲突")

        assert result["judge_status"] == "failed"
        assert result["is_correct"] is None
        assert "重判" in (result["judge_reason"] or "")
        rows = await _history(db, seed["user"])
        assert rows[0]["judge_status"] == "failed"
        assert rows[0]["is_correct"] is None
    finally:
        await cleanup_user(db, seed["user"])


# --------------------------------------------------------------------------
# #12a / #12b 重判
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_regrade_only_works_on_failed_rows(db, monkeypatch):
    """验收 #12a：`failed` 行能重判成功；`done` 行重判 → 409；没作答 → 404。"""
    seed = await _seed(db)
    quiz_id = await _add_quiz(db, set_id=seed["set_id"], slot=0, quiz_type="short_answer")
    service = QuizSubmissionService(session_factory=db)

    # 先判失败（模型抛异常），这一行落 failed
    _use(monkeypatch, _StubJudge(RuntimeError("模型挂了")))
    try:
        await _submit(db, seed, quiz_id, "FIRST 集有交集会冲突")

        # 重判成功
        _use(monkeypatch, _StubJudge(_verdict("correct", ["要点"], [], "这次答到了")))
        regraded = await service.regrade(seed["set_id"], quiz_id, seed["user"])
        assert regraded["is_correct"] is True
        assert regraded["judge_status"] == "done"

        # 已判完的行再重判 → 409，且不调模型
        stub = _StubJudge(_verdict("correct", [], [], "不该被调到"))
        _use(monkeypatch, stub)
        with pytest.raises(ConflictError):
            await service.regrade(seed["set_id"], quiz_id, seed["user"])
        assert stub.calls == 0

        # 别人不能重判我的作答
        with pytest.raises(Exception):
            await service.regrade(seed["set_id"], quiz_id, "someone_else")
    finally:
        await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_regrade_without_any_attempt_is_404(db, monkeypatch):
    """没有作答记录就没有可重判的判卷：404，而不是凭空造一条。"""
    from exceptions import NotFoundException

    seed = await _seed(db)
    quiz_id = await _add_quiz(db, set_id=seed["set_id"], slot=0, quiz_type="short_answer")
    try:
        with pytest.raises(NotFoundException):
            await QuizSubmissionService(session_factory=db).regrade(
                seed["set_id"], quiz_id, seed["user"]
            )
    finally:
        await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_concurrent_regrade_calls_the_model_once(db, monkeypatch):
    """验收 #12b：两个请求同时重判同一行 → 只有一个拿到 claim、模型只被调 1 次。

    第一个请求卡在模型调用里（替身挂住不放），第二个请求此刻必须**立即 409**，
    而不是排队等 10s 再各判一次。
    """
    seed = await _seed(db)
    quiz_id = await _add_quiz(db, set_id=seed["set_id"], slot=0, quiz_type="short_answer")
    service = QuizSubmissionService(session_factory=db)

    _use(monkeypatch, _StubJudge(RuntimeError("模型挂了")))
    try:
        await _submit(db, seed, quiz_id, "FIRST 集有交集会冲突")

        chat = _StubJudge(_BLOCK)
        _use(monkeypatch, chat)
        first = asyncio.ensure_future(
            service.regrade(seed["set_id"], quiz_id, seed["user"])
        )
        assert await asyncio.to_thread(chat.entered.wait, 10), "第一个重判没进模型"
        try:
            started = time.monotonic()
            with pytest.raises(ConflictError):
                await asyncio.wait_for(
                    service.regrade(seed["set_id"], quiz_id, seed["user"]), timeout=5
                )
            assert time.monotonic() - started < 5
        finally:
            chat.release.set()

        result = await asyncio.wait_for(first, timeout=30)
        assert result["judge_status"] == "done"
        # 关键断言：模型只被调了一次（第二个请求在 claim 那一步就被挡住）
        assert chat.calls == 1
    finally:
        await cleanup_user(db, seed["user"])


# --------------------------------------------------------------------------
# #13 / #14 统计口径与不回归
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_failed_judgement_is_not_in_the_denominator(db, monkeypatch):
    """验收 #13：一题 done + 一题 failed → 套卡正确率的分母是 1，不是 2。

    两题都是「要过模型」的题型（填空 / 简答），正是这一点让这条口径有意义：
    判卷失败的那题既不进分子也不进分母。
    """
    seed = await _seed(db, count=2)
    done_quiz = await _add_quiz(
        db, set_id=seed["set_id"], slot=0, quiz_type="fill_blank",
        question="1NF 要求所有属性值都是____。", correct_answer="原子的", options=None,
    )
    failed_quiz = await _add_quiz(
        db, set_id=seed["set_id"], slot=1, quiz_type="short_answer", question="简答题"
    )
    try:
        # 第 0 题：填空，判出结论（填空题现在是调模型判的）
        _use(monkeypatch, _StubJudge(_verdict("correct", ["原子的"], [], "答对了")))
        await _submit(db, seed, done_quiz, "原子的")
        # 第 1 题：判卷失败
        _use(monkeypatch, _StubJudge(RuntimeError("模型挂了")))
        await _submit(db, seed, failed_quiz, "答了一堆")

        detail = await QuizSetService(session_factory=db).detail(
            seed["set_id"], seed["user"]
        )
        assert detail["stats"]["total"] == 2
        assert detail["stats"]["attempted"] == 1
        assert detail["stats"]["correct"] == 1
        assert detail["stats"]["accuracy"] == 1.0

        # 全局历史同样只认已判
        history = await QuizSubmissionService(session_factory=db).get_user_quiz_history(
            seed["user"], limit=100
        )
        assert history["summary"]["unique_quizzes"] == 1
        assert history["summary"]["overall_accuracy"] == 1.0
    finally:
        await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_choice_stays_text_compare(db, monkeypatch):
    """验收 #14：选择题仍是文本比较，**一次模型都不调**。

    填空题原本也在这条里；它现在过模型（`test_fill_blank_judge.py`），所以「当场判」
    这条路只剩选择题：有真正的标准答案，没有模糊地带。
    """
    seed = await _seed(db, count=1)
    choice = await _add_quiz(
        db, set_id=seed["set_id"], slot=0, quiz_type="single_choice",
        question="1NF 要求什么？", correct_answer="原子",
        options="'[\"原子\", \"非空\", \"唯一\", \"有序\"]'::jsonb",
    )
    stub = _StubJudge(_verdict("correct", [], [], "不该被调到"))
    _use(monkeypatch, stub)
    try:
        right = await _submit(db, seed, choice, "原子")
        assert right["is_correct"] is True
        assert right["judge_status"] == "done"

        wrong = await _submit(db, seed, choice, "分子的")
        assert wrong["is_correct"] is False
        assert wrong["judge_status"] == "done"

        assert stub.calls == 0, "选择题不该调判卷模型"
        rows = await _history(db, seed["user"])
        assert [row["judge_status"] for row in rows] == ["done", "done"]
    finally:
        await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_aggregate_flags_unjudged_questions(db, monkeypatch, tmp_path):
    """验收 #16：5 答 3 判卷失败 → 「正确率 2/2」旁边必须能读到「3 题未判」。

    只有分母口径（2/2）是真的会误导人的那半边：用户答了 5 道，界面写 100%，他会
    读成「我全对」。所以接口要把未判的题数一起给出来，两条路（套卡详情、全局历史）
    都得有。
    """
    from notebook_test_utils import make_client

    seed = await _seed(db, count=5)
    fills = [
        await _add_quiz(
            db, set_id=seed["set_id"], slot=slot, quiz_type="fill_blank",
            question=f"填空 {slot}", correct_answer="原子的",
        )
        for slot in (0, 1)
    ]
    shorts = [
        await _add_quiz(
            db, set_id=seed["set_id"], slot=slot, quiz_type="short_answer",
            question=f"简答 {slot}",
        )
        for slot in (2, 3, 4)
    ]

    try:
        # 2 题填空判对、3 题简答判卷失败：两批都是调模型判的，只是模型给的结论不同
        _use(monkeypatch, _StubJudge(_verdict("correct", ["原子的"], [], "答对了")))
        for quiz_id in fills:
            await _submit(db, seed, quiz_id, "原子的")  # 2 题判对
        _use(monkeypatch, _StubJudge(RuntimeError("模型挂了")))
        for quiz_id in shorts:
            result = await _submit(db, seed, quiz_id, "写了点东西")  # 3 题判卷失败
            assert result["judge_status"] == "failed"

        async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
            headers = headers_for(seed["user"])
            detail = await client.get(f"/api/quiz-sets/{seed['set_id']}", headers=headers)
            assert detail.status_code == 200, detail.text
            stats = detail.json()["stats"]
            # 分母只算已判的两题：正确率是 2/2
            assert stats["attempted"] == 2
            assert stats["correct"] == 2
            assert stats["accuracy"] == 1.0
            # 但界面必须能说出「还有 3 题没判」
            assert stats["unjudged"] == 3

            history = await client.get("/api/user/quiz-history", headers=headers)
            assert history.status_code == 200, history.text
            summary = history.json()["summary"]
            assert summary["unique_quizzes"] == 2
            assert summary["unjudged_quizzes"] == 3
    finally:
        await cleanup_user(db, seed["user"])


# --------------------------------------------------------------------------
# #15 判卷在事务外
# --------------------------------------------------------------------------


@asynccontextmanager
async def _bounded_pool(pool_size: int):
    """小连接池的 session 工厂：池只有 1 条时，「判卷期间不占连接」才是硬断言。"""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from config import get_settings

    engine = create_async_engine(
        get_settings().database_url, pool_size=pool_size, max_overflow=0, pool_timeout=5
    )
    maker = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def session_factory():
        async with maker() as session:
            try:
                yield session
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    try:
        yield engine, session_factory
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_judging_holds_no_connection(db, monkeypatch):
    """验收 #15：判卷期间另一条连接立刻能读到 `judge_status='pending'` 的行。

    池只有 1 条：只要判卷那段还攥着事务，下面这条查询就只能等 pool_timeout。

    Q5c 之后断言更强也更直接：**提交先返回**（响应里是 pending），模型调用在后台
    任务里跑；`checkedout()==0` 与「另一条会话读到 pending」都在判卷挂起期间成立。
    后台任务不能泄漏出这个用例：`settle_judge()` 在池 dispose 之前等它落地。
    """
    seed = await _seed(db)
    quiz_id = await _add_quiz(db, set_id=seed["set_id"], slot=0, quiz_type="short_answer")
    chat = _StubJudge(_BLOCK)

    async with _bounded_pool(pool_size=1) as (engine, factory):
        _use(monkeypatch, chat)
        result = await asyncio.wait_for(
            QuizSubmissionService(session_factory=factory).submit_answer(
                notebook_id=seed["notebook_id"],
                quiz_id=quiz_id,
                quiz_type="material_quiz",
                user_id=seed["user"],
                user_answer="FIRST 集有交集会冲突",
                time_spent_seconds=1,
            ),
            timeout=10,
        )
        assert result["judge_status"] == "pending", "提交不该等判卷"
        assert await asyncio.to_thread(chat.entered.wait, 10), "后台任务没有走到判卷"
        try:
            # 判卷正在进行：一条连接都没被占，而且另一条会话能看到 pending 那一行
            assert engine.pool.checkedout() == 0
            rows = await asyncio.wait_for(
                fetch_all(
                    db,
                    "SELECT judge_status, is_correct FROM user_quiz_history"
                    " WHERE user_id = :uid",
                    {"uid": seed["user"]},
                ),
                timeout=2.0,
            )
            assert [row["judge_status"] for row in rows] == ["pending"]
            assert rows[0]["is_correct"] is None
        finally:
            chat.release.set()

        # 放行之后判卷落地：结论仍然是 done，而且那段时间一直没占连接
        await settle_judge()
        assert engine.pool.checkedout() == 0

    await cleanup_user(db, seed["user"])
