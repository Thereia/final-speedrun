"""填空题接入 AI 判卷：Q4 只做了一半，当时只有简答题过模型。

## 口径（用户多次确认）

- 选择题有真正的标准答案 → 文本/下标比较，**不过模型**
- 填空、简答 → 模型判卷：参考要点只做参考，方向对即可，小细节错只纠正不判错
- 数值必须严格相等（`12.5` == `十二点五` == `25/2`，`12.5` != `13`）；
  参考答案是无限小数或位数很多时允许四舍五入（`16.666666…` → `16.7`，
  `19.79486` → `19.8`，但 `19.7` 不对）

## 这个文件钉两层，别混

1. **prompt 层**（纯函数，不碰库不联网）：判卷标准**全部写在 prompt 里，没有一行
   代码判数值**（用户明确不要代码判数值）。所以这层钉的是「规则真的进了那段文字」
   ——按题型措辞、参考要点只做参考、短答案不判错、数值严格相等 + 四舍五入例外。
2. **链路层**（真库 + 打桩模型）：填空题提交会调一次模型、选择题一次都不调、
   结论落 `done` / `failed`、判卷在事务外、`failed` 能重判；模型给出的
   `user_value` / `reference_value` 要落进 `judge_reason`，否则「12.5 判对」事后查不到。

判得对不对是模型的事：`#5`–`#7` 在链路层是打桩的，真正保证在 prompt 层那几条断言。
"""

from __future__ import annotations

import asyncio
import json
import threading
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
    settle_judge,
    settle_latest_row,
    unique_user,
)
from services import quiz_judge_service as judge_module
from services.notebook_service import NotebookService
from services.quiz_judge_service import (
    JudgeVerdict,
    judge_answer,
    judge_verdict_to_result,
    parse_verdict,
    render_judge_prompt,
)
from services.quiz_set_service import QuizSetService
from services.quiz_submission_service import QuizSubmissionService

requires_db = pytest.mark.integration(
    pytest.mark.skipif(
        not db_available(), reason="需要真实 PostgreSQL（判卷状态与重判都在库里）"
    )
)

# 填空题的两种参考：一个是词（同名/同义要算对），一个是数值（严格相等）
_SHORT_SJF = "短作业优先"
_REFERENCE_NUMERIC = "12.5"


# ==========================================================================
# 一、prompt 层：判卷标准全部写在 prompt 里
# ==========================================================================


def test_fill_blank_prompt_is_worded_for_fill_blank():
    """同一份规则，题干是填空题就得说「填空题」：模型要知道自己在判哪一种。"""
    prompt = render_judge_prompt(
        question="进程调度算法里，哪种算法让平均等待时间最小？",
        reference_answer=_SHORT_SJF,
        user_answer="短进程优先",
        quiz_type="fill_blank",
    )
    assert "填空题" in prompt
    assert "简答题" not in prompt


def test_short_answer_prompt_is_still_worded_for_short_answer():
    """简答那条路不能被填空题的字样带跑。"""
    prompt = render_judge_prompt(
        question="LL(1) 为什么要求 FIRST 集不相交？",
        reference_answer="1. 预测分析表会冲突",
        user_answer="表格里一个格子会撞车",
        quiz_type="short_answer",
    )
    assert "简答题" in prompt
    assert "填空题" not in prompt


def test_prompt_says_reference_points_are_only_a_reference():
    """要点只做参考：方向一致即可，不要求逐条对齐，不同但正确的说法判对。"""
    prompt = render_judge_prompt(
        question="题干", reference_answer="要点", user_answer="答案", quiz_type="fill_blank"
    )
    assert "只做参考" in prompt
    assert "不要求逐条对齐" in prompt
    assert "方向" in prompt


def test_prompt_says_short_answers_are_not_wrong_for_being_short():
    """答案短不等于错：填空题的答案本来就只有一个词/一个数值。"""
    prompt = render_judge_prompt(
        question="题干", reference_answer="要点", user_answer="答案", quiz_type="fill_blank"
    )
    assert "不要因为" in prompt and "短" in prompt


def test_prompt_carries_the_strict_numeric_rule():
    """数值规则整条进 prompt：等价写法、不允许近似、四舍五入例外都要写出来。

    这是 #5–#7 的真保证：代码里没有一行判数值（用户明确不要），模型只能靠这段文字。
    """
    prompt = render_judge_prompt(
        question="平均周转时间是多少？",
        reference_answer=_REFERENCE_NUMERIC,
        user_answer="十三",
        quiz_type="fill_blank",
    )
    # 等价写法算对
    assert "十二点五" in prompt
    assert "25/2" in prompt
    # 近似写法算错
    assert "13" in prompt
    # 四舍五入的例外，三个例子都要给全（对的那个和错的那个）
    assert "四舍五入" in prompt
    assert "16.666666" in prompt and "16.7" in prompt
    assert "19.79486" in prompt and "19.8" in prompt and "19.7" in prompt


def test_prompt_still_judges_empty_talk_as_incorrect():
    """空话判错这条规则不能因为改写 prompt 掉了（原来的 #8 验收）。"""
    prompt = render_judge_prompt(
        question="题干", reference_answer="要点", user_answer="对的", quiz_type="fill_blank"
    )
    assert "对的" in prompt and "incorrect" in prompt


def test_verdict_values_are_written_into_the_reason():
    """`user_value` / `reference_value` 要落进给学生看的那段理由里（可查）。"""
    is_correct, reason = judge_verdict_to_result(
        JudgeVerdict(
            verdict="incorrect",
            covered=[],
            missing=["12.5"],
            reason="数值对不上",
            user_value="13",
            reference_value="12.5",
        )
    )
    assert is_correct is False
    assert "13" in reason and "12.5" in reason
    # 单独一段，便于人眼与日志里定位「判的是哪两个数」
    assert "数值核对" in reason


def test_equivalent_numeric_writing_keeps_the_values_out_of_the_reason():
    """12.5 判对时两个值**不进**理由：那等于把参考答案念给学生（Q5b §2.3）。

    判对只给评价，两个数值只进 `quiz_judge_done` 日志——事后排查靠日志，
    展示靠理由，两件不同的事。
    """
    is_correct, reason = judge_verdict_to_result(
        JudgeVerdict(
            verdict="correct",
            covered=["12.5"],
            missing=[],
            reason="同一个值的另一种写法",
            user_value="十二点五",
            reference_value="12.5",
        )
    )
    assert is_correct is True
    assert reason == "同一个值的另一种写法"
    assert "数值核对" not in reason
    assert "十二点五" not in reason and "12.5" not in reason


def test_reason_without_values_has_no_numeric_line():
    """不涉及数值的题（同义表述那种）不该凭空多出一行「数值核对」。"""
    is_correct, reason = judge_verdict_to_result(
        JudgeVerdict(
            verdict="correct", covered=["短作业优先"], missing=[], reason="用词不同，意思一致"
        )
    )
    assert is_correct is True
    assert "数值核对" not in reason


def test_parse_keeps_numeric_values_and_tolerates_junk():
    """中间值是可选字段：能给就给（数字也收），给不出来就是 null，别毁掉整次判卷。"""
    parsed = parse_verdict(
        json.dumps(
            {
                "verdict": "incorrect",
                "user_value": 13,
                "reference_value": "12.5",
                "covered": [],
                "missing": [],
                "reason": "不相等",
            },
            ensure_ascii=False,
        )
    )
    assert parsed.user_value == "13"
    assert parsed.reference_value == "12.5"

    bare = parse_verdict(json.dumps({"verdict": "correct", "reason": "对"}))
    assert bare.user_value is None
    assert bare.reference_value is None


# ==========================================================================
# 二、链路层：真库 + 打桩模型
# ==========================================================================


class _StubJudge:
    """判卷模型替身：按脚本回正文、记下被调几次与被喂了什么 prompt。"""

    def __init__(self, reply) -> None:
        self.reply = reply
        self.calls = 0
        self.prompts: list[str] = []
        self.entered = threading.Event()
        self.release = threading.Event()
        self._lock = threading.Lock()

    def text_with_finish_reason(
        self, messages, *, session_id=None, temperature=None, max_tokens=None,
        deadline_at=None, stage=None
    ):
        with self._lock:
            self.calls += 1
            self.prompts.append(messages[0]["content"])
            reply = self.reply
        if reply is _BLOCK:
            self.entered.set()
            self.release.wait(30)
            reply = _verdict_json("correct", ["要点"], [], "答对了")
        if isinstance(reply, BaseException):
            raise reply
        return reply, "stop"


_BLOCK = object()


def _verdict_json(
    verdict: str, covered, missing, reason: str, *, user_value=None, reference_value=None
) -> str:
    return json.dumps(
        {
            "verdict": verdict,
            "user_value": user_value,
            "reference_value": reference_value,
            "covered": covered,
            "missing": missing,
            "reason": reason,
        },
        ensure_ascii=False,
    )


def _use(monkeypatch, stub) -> None:
    monkeypatch.setattr(judge_module, "get_chat_client", lambda: stub)


async def _seed(db, *, count: int = 1) -> dict:
    """一本笔记本 + 一张套卡（create 只落一行 pending，不调 LLM）。"""
    user = unique_user("t_fillai")
    notebook_id = (
        await NotebookService(session_factory=db).create(user_id=user, title="填空判卷")
    )["notebook_id"]
    created = await QuizSetService(session_factory=db).create(
        notebook_id=notebook_id,
        user_id=user,
        requested_count=count,
        quiz_types=["fill_blank"],
    )
    return {"user": user, "notebook_id": notebook_id, "set_id": created["id"]}


async def _add_quiz(
    db,
    *,
    set_id: str,
    slot: int,
    quiz_type: str,
    question: str,
    correct_answer: str,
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


async def _submit(db, seed: dict, quiz_id: str, answer: str) -> dict:
    """提交 → 等后台判卷落地 → 把库里的结论并进返回的 dict。

    Q5c 起提交是异步的：响应本身只有 `judge_status='pending'`，结论由后台任务写库。
    所以这里用 `settle_judge()`（= `drain_judge_tasks()`）等它写完——**不轮询**，因此
    不 flaky——再把那一行的判卷结论读回来拼进返回值。用例体继续按「提交之后的结论」
    断言，而那份结论仍然就是用户在详情里看到的同一个东西。
    """
    result = await QuizSubmissionService(session_factory=db).submit_answer(
        notebook_id=seed["notebook_id"],
        quiz_id=quiz_id,
        quiz_type="material_quiz",
        user_id=seed["user"],
        user_answer=answer,
        time_spent_seconds=3,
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


@requires_db
@pytest.mark.asyncio
async def test_fill_blank_submit_calls_the_model_once(db, monkeypatch):
    """验收 #1：填空题提交 → 模型被调 1 次、`judge_status='done'`、结论落库。"""
    seed = await _seed(db)
    quiz_id = await _add_quiz(
        db, set_id=seed["set_id"], slot=0, quiz_type="fill_blank",
        question="进程调度里让平均等待时间最小的算法是？", correct_answer=_SHORT_SJF,
    )
    stub = _StubJudge(_verdict_json("correct", ["短作业优先"], [], "答到了"))
    _use(monkeypatch, stub)
    try:
        result = await _submit(db, seed, quiz_id, "短作业优先")

        assert stub.calls == 1, "填空题必须过判卷模型"
        assert result["judge_status"] == "done"
        assert result["is_correct"] is True
        rows = await _history(db, seed["user"])
        assert [row["judge_status"] for row in rows] == ["done"]
        assert rows[0]["is_correct"] is True
        # 题型真的传到了 prompt：模型知道自己在判填空题
        assert "填空题" in stub.prompts[0]
    finally:
        await cleanup_user(db, seed["user"])


@requires_db
@pytest.mark.asyncio
async def test_single_choice_submit_never_calls_the_model(db, monkeypatch):
    """验收 #2：选择题仍走文本比较，模型一次都不调。"""
    seed = await _seed(db)
    quiz_id = await _add_quiz(
        db, set_id=seed["set_id"], slot=0, quiz_type="single_choice",
        question="1NF 要求什么？", correct_answer="原子",
        options="'[\"原子\", \"非空\", \"唯一\", \"有序\"]'::jsonb",
    )
    stub = _StubJudge(_verdict_json("correct", [], [], "不该被调到"))
    _use(monkeypatch, stub)
    try:
        right = await _submit(db, seed, quiz_id, "原子")
        assert right["is_correct"] is True
        assert right["judge_status"] == "done"

        wrong = await _submit(db, seed, quiz_id, "非空")
        assert wrong["is_correct"] is False
        assert wrong["judge_status"] == "done"

        assert stub.calls == 0, "选择题有标准答案，不该买一次模型调用"
        assert [row["judge_status"] for row in await _history(db, seed["user"])] == [
            "done",
            "done",
        ]
    finally:
        await cleanup_user(db, seed["user"])


@requires_db
@pytest.mark.asyncio
async def test_synonym_answer_is_correct(db, monkeypatch):
    """验收 #3：参考「短作业优先」、答「短进程优先」→ correct（用词差异只纠正）。"""
    seed = await _seed(db)
    quiz_id = await _add_quiz(
        db, set_id=seed["set_id"], slot=0, quiz_type="fill_blank",
        question="进程调度里让平均等待时间最小的算法是？", correct_answer=_SHORT_SJF,
    )
    _use(
        monkeypatch,
        _StubJudge(
            _verdict_json(
                "correct", ["短作业优先"], [],
                "你写的是「短进程优先」，与参考的「短作业优先」是同一个算法，只是用词不同",
            )
        ),
    )
    try:
        result = await _submit(db, seed, quiz_id, "短进程优先")

        assert result["is_correct"] is True
        assert result["judge_status"] == "done"
        # 用词差异要能在理由里读到：只判对不给说法，用户会以为模型没看
        assert "用词" in (result["judge_reason"] or "")
    finally:
        await cleanup_user(db, seed["user"])


@requires_db
@pytest.mark.asyncio
async def test_wrong_concept_is_incorrect(db, monkeypatch):
    """验收 #4：问周转时间、答「响应时间」→ incorrect（概念错不是细节错）。"""
    seed = await _seed(db)
    quiz_id = await _add_quiz(
        db, set_id=seed["set_id"], slot=0, quiz_type="fill_blank",
        question="从提交到完成所用的时间叫什么？", correct_answer="周转时间",
    )
    _use(
        monkeypatch,
        _StubJudge(
            _verdict_json("incorrect", [], ["周转时间"], "答的是响应时间，那是另一个概念")
        ),
    )
    try:
        result = await _submit(db, seed, quiz_id, "响应时间")

        assert result["is_correct"] is False
        assert result["judge_status"] == "done"
        assert "响应时间" in (result["judge_reason"] or "")
    finally:
        await cleanup_user(db, seed["user"])


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["十二点五", "25/2", "12.5"])
async def test_equivalent_numeric_writing_is_correct(db, monkeypatch, answer):
    """验收 #5：参考 `12.5`，答「十二点五」/「25/2」/`12.5` 都算对。

    模型是打桩的；这条钉的是「同一个数值的不同写法进判卷后，链路按 correct 落库」
    以及**判对时不给数值行**（Q5b §2.3：给了就等于念出参考答案）。真正的判据在
    prompt（见上面那几条纯函数用例）。
    """
    seed = await _seed(db)
    quiz_id = await _add_quiz(
        db, set_id=seed["set_id"], slot=0, quiz_type="fill_blank",
        question="该作业的平均周转时间是多少？", correct_answer=_REFERENCE_NUMERIC,
    )
    _use(
        monkeypatch,
        _StubJudge(
            _verdict_json(
                "correct", ["12.5"], [], "同一个值的另一种写法",
                user_value=answer, reference_value=_REFERENCE_NUMERIC,
            )
        ),
    )
    try:
        result = await _submit(db, seed, quiz_id, answer)

        assert result["is_correct"] is True
        reason = result["judge_reason"] or ""
        assert "数值核对" not in reason
        assert f"作答 {answer}" not in reason
    finally:
        await cleanup_user(db, seed["user"])


@requires_db
@pytest.mark.asyncio
async def test_numeric_mismatch_is_incorrect_and_reason_shows_both_values(db, monkeypatch):
    """验收 #6：参考 `12.5`、答 `13` → incorrect，且两个值都出现在理由里。"""
    seed = await _seed(db)
    quiz_id = await _add_quiz(
        db, set_id=seed["set_id"], slot=0, quiz_type="fill_blank",
        question="该作业的平均周转时间是多少？", correct_answer=_REFERENCE_NUMERIC,
    )
    _use(
        monkeypatch,
        _StubJudge(
            _verdict_json(
                "incorrect", [], ["12.5"], "13 与 12.5 不相等",
                user_value="13", reference_value=_REFERENCE_NUMERIC,
            )
        ),
    )
    try:
        result = await _submit(db, seed, quiz_id, "13")

        assert result["is_correct"] is False
        reason = result["judge_reason"] or ""
        assert "13" in reason and _REFERENCE_NUMERIC in reason
        assert "数值核对" in reason
        rows = await _history(db, seed["user"])
        assert "13" in (rows[0]["judge_reason"] or "")
    finally:
        await cleanup_user(db, seed["user"])


@requires_db
@pytest.mark.asyncio
async def test_long_decimal_rounding_is_accepted_but_not_loose(db, monkeypatch):
    """验收 #7：参考 `19.79486`，答 `19.8` 算对，答 `19.7` 算错。"""
    seed = await _seed(db, count=2)
    quiz_id = await _add_quiz(
        db, set_id=seed["set_id"], slot=0, quiz_type="fill_blank",
        question="平均带权周转时间是多少？（保留一位小数）", correct_answer="19.79486",
    )
    try:
        _use(
            monkeypatch,
            _StubJudge(
                _verdict_json(
                    "correct", ["19.79486"], [], "参考值是长小数，四舍五入到一位小数",
                    user_value="19.8", reference_value="19.79486",
                )
            ),
        )
        rounded = await _submit(db, seed, quiz_id, "19.8")
        assert rounded["is_correct"] is True
        # 判对时那个数不进理由（它就是参考答案的近似值）
        assert "19.8" not in (rounded["judge_reason"] or "")

        _use(
            monkeypatch,
            _StubJudge(
                _verdict_json(
                    "incorrect", [], ["19.79486"], "19.7 与 19.79486 差得超出四舍五入",
                    user_value="19.7", reference_value="19.79486",
                )
            ),
        )
        loose = await _submit(db, seed, quiz_id, "19.7")
        assert loose["is_correct"] is False
    finally:
        await cleanup_user(db, seed["user"])


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize("filler", ["对的", "不会"])
async def test_filler_answer_is_incorrect(db, monkeypatch, filler):
    """验收 #8：答「对的」「不会」→ incorrect（没有实质内容）。"""
    seed = await _seed(db)
    quiz_id = await _add_quiz(
        db, set_id=seed["set_id"], slot=0, quiz_type="fill_blank",
        question="进程调度里让平均等待时间最小的算法是？", correct_answer=_SHORT_SJF,
    )
    _use(
        monkeypatch,
        _StubJudge(_verdict_json("incorrect", [], ["短作业优先"], "没有实质内容")),
    )
    try:
        result = await _submit(db, seed, quiz_id, filler)

        assert result["is_correct"] is False
        assert result["judge_status"] == "done"
        rows = await _history(db, seed["user"])
        assert rows[0]["user_answer"] == filler
    finally:
        await cleanup_user(db, seed["user"])


@requires_db
@pytest.mark.asyncio
async def test_short_answer_than_the_reference_is_still_correct(db, monkeypatch):
    """验收 #9：参考五个字、只答三个字但意思对 → correct（不因篇幅短判错）。"""
    seed = await _seed(db)
    quiz_id = await _add_quiz(
        db, set_id=seed["set_id"], slot=0, quiz_type="fill_blank",
        question="进程调度里让平均等待时间最小的算法是？", correct_answer="短作业优先算法",
    )
    _use(
        monkeypatch,
        _StubJudge(_verdict_json("correct", ["短作业优先"], [], "意思一致，只是省略了「算法」")),
    )
    try:
        result = await _submit(db, seed, quiz_id, "短作业")

        assert result["is_correct"] is True
    finally:
        await cleanup_user(db, seed["user"])


@requires_db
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
async def test_fill_blank_judge_failure_keeps_the_submission_successful(
    db, monkeypatch, failure
):
    """验收 #10：填空判卷抛异常/超时/429 → `failed` + `is_correct` 为 NULL + 提交仍成功。

    知识点：填空以前是「当场文本比较」，永远不会失败；改成模型判卷之后，
    它和简答共用同一条失败面，不能把「没判出来」显示成「答错了」。
    """
    seed = await _seed(db)
    quiz_id = await _add_quiz(
        db, set_id=seed["set_id"], slot=0, quiz_type="fill_blank",
        question="进程调度里让平均等待时间最小的算法是？", correct_answer=_SHORT_SJF,
    )
    _use(monkeypatch, _StubJudge(failure))
    try:
        result = await _submit(db, seed, quiz_id, "短作业优先")

        assert result["judge_status"] == "failed"
        assert result["is_correct"] is None
        assert "重判" in (result["judge_reason"] or "")
        rows = await _history(db, seed["user"])
        assert rows[0]["judge_status"] == "failed"
        assert rows[0]["is_correct"] is None
    finally:
        await cleanup_user(db, seed["user"])


@requires_db
@pytest.mark.asyncio
async def test_failed_fill_blank_can_be_regraded(db, monkeypatch):
    """填空判卷失败后可重判：`regrade` 的题型闸门不能再只放简答题。"""
    seed = await _seed(db)
    quiz_id = await _add_quiz(
        db, set_id=seed["set_id"], slot=0, quiz_type="fill_blank",
        question="进程调度里让平均等待时间最小的算法是？", correct_answer=_SHORT_SJF,
    )
    service = QuizSubmissionService(session_factory=db)
    _use(monkeypatch, _StubJudge(RuntimeError("模型挂了")))
    try:
        await _submit(db, seed, quiz_id, "短作业优先")

        _use(monkeypatch, _StubJudge(_verdict_json("correct", ["短作业优先"], [], "这次判出来了")))
        regraded = await service.regrade(seed["set_id"], quiz_id, seed["user"])
        assert regraded["is_correct"] is True
        assert regraded["judge_status"] == "done"

        # 已判完的再重判仍是 409，且不调模型
        stub = _StubJudge(_verdict_json("correct", [], [], "不该被调到"))
        _use(monkeypatch, stub)
        with pytest.raises(ConflictError):
            await service.regrade(seed["set_id"], quiz_id, seed["user"])
        assert stub.calls == 0
    finally:
        await cleanup_user(db, seed["user"])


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


@requires_db
@pytest.mark.asyncio
async def test_fill_blank_judging_happens_outside_the_transaction(db, monkeypatch):
    """验收 #11：填空判卷期间另一条连接立刻能读到 `pending` 行。

    填空以前是同步文本比较（不耗时、不占连接）；改成模型判卷之后，那 10s 必须
    和简答一样待在事务外，否则并发一上来就吃光连接池。

    Q5c 之后这一幕更直接：提交先返回（pending），模型调用在后台任务里。判卷挂起
    期间池里一条连接都不该被占，后台任务也不能泄漏出这个用例（`settle_judge()`
    在池 dispose 之前等它落地）。
    """
    seed = await _seed(db)
    quiz_id = await _add_quiz(
        db, set_id=seed["set_id"], slot=0, quiz_type="fill_blank",
        question="进程调度里让平均等待时间最小的算法是？", correct_answer=_SHORT_SJF,
    )
    chat = _StubJudge(_BLOCK)

    async with _bounded_pool(pool_size=1) as (engine, factory):
        _use(monkeypatch, chat)
        result = await asyncio.wait_for(
            QuizSubmissionService(session_factory=factory).submit_answer(
                notebook_id=seed["notebook_id"],
                quiz_id=quiz_id,
                quiz_type="material_quiz",
                user_id=seed["user"],
                user_answer="短作业优先",
                time_spent_seconds=1,
            ),
            timeout=10,
        )
        assert result["judge_status"] == "pending", "提交不该等判卷"
        assert await asyncio.to_thread(chat.entered.wait, 10), "后台任务没有走到判卷"
        try:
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

        await settle_judge()
        assert engine.pool.checkedout() == 0

    await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_judge_answer_forwards_the_quiz_type_into_the_prompt(monkeypatch):
    """判卷入口把题型原样带进 prompt：填空说填空、简答说简答（纯函数，不碰库）。"""
    stub = _StubJudge(_verdict_json("correct", [], [], "对"))
    _use(monkeypatch, stub)

    await judge_answer(
        question="题干",
        reference_answer="要点",
        user_answer="答案",
        quiz_type="fill_blank",
    )
    await judge_answer(
        question="题干",
        reference_answer="要点",
        user_answer="答案",
        quiz_type="short_answer",
    )

    assert "填空题" in stub.prompts[0]
    assert "简答题" in stub.prompts[1]
    # 题干、参考、作答三样都得在（判卷没有别的输入）
    assert "题干" in stub.prompts[0] and "要点" in stub.prompts[0]
