"""Q5c：判卷异步化 —— 施工单 `docs/archive/spec-q5c-async-judge.md` §6 的验收。

本文件是那一节 24 条里**后端**的部分（#1–#17、#22），编号与施工单逐条对应。前端的
#18–#21 在 `frontend/src/tests/quiz-set-judge-pending.test.ts`，#23 是三套测试全量，
#24 是真浏览器用例（`frontend/e2e/quiz-history-verify.mjs`）。

## 这一批用例共同的前提

提交不再等判卷：`submit_answer` 落一行 `judge_status='pending'` 就返回，模型调用排进
后台任务（`services/judge_scheduler.py`）。所以断言分两类盯：

- **要断言「判完之后」**：`settle_judge()`（= `wait_judge_tasks()`，等到任务真结束，
  **不轮询**，因此不 flaky）。注意不能用 `drain_judge_tasks()`——那个会先 cancel，
  取消一个还没被调度的任务等于一次都没判。
- **要断言「判卷在飞」**：桩挂在 `threading.Event` 上（`_StubJudge(_BLOCK)` 那套），
  测试自己决定什么时候放行。

时间一律由**数据库**算：这台机器上应用进程与 VM 里的 PG 差过 10 小时（实测），
用例里凡涉及「滞留 / 刚提交」的造数都用 SQL 的 `now()` 与 `interval`，不用 Python 的
`datetime.now()`——否则会造出「10 小时前提交的 pending」，那是另一条用例的场景。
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

from notebook_test_utils import (
    cleanup_user,
    db_available,
    fetch_all,
    headers_for,
    settle_judge,
    unique_user,
)
from services import judge_scheduler
from services import quiz_judge_service as judge_module
from services.notebook_service import NotebookService
from services.quiz_set_service import QuizSetService
from services.quiz_submission_service import QuizSubmissionService

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not db_available(), reason="需要真实 PostgreSQL（user_quiz_history 与统计都在库里）"
    ),
]

_REFERENCE = "短作业优先"
_OPTIONS = ["先来先服务", "短作业优先", "响应比高者优先"]
_BLOCK = object()


# --------------------------------------------------------------------------
# 造数 / 替身
# --------------------------------------------------------------------------


async def _seed(db, *, count: int = 2) -> dict:
    """一本笔记本 + 一张套卡（`create` 只落一行 pending，不调 LLM）。"""
    user = unique_user("t_q5c")
    notebook_id = (
        await NotebookService(session_factory=db).create(user_id=user, title="异步判卷")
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
    quiz_type: str = "fill_blank",
    question: str = "进程调度里让平均等待时间最小的算法是？",
    correct_answer: str = _REFERENCE,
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


async def _answer(
    db,
    seed: dict,
    quiz_id: str,
    *,
    judge_status: str,
    judge_verdict: str | None = None,
    is_correct: bool | None = None,
    judge_reason: str | None = None,
    attempt: int = 1,
    age_seconds: int = 0,
) -> uuid.UUID:
    """直接写一条作答记录。

    `age_seconds` 用 **DB 时钟**往回推（`now() - interval`）：滞留判据是在库里算的，
    造数也必须用同一个时钟，否则两台机器的时钟差会把「刚提交」造成「10 小时前」。
    """
    history_id = uuid.uuid4()
    async with db() as session:
        await session.execute(
            text(
                """
                INSERT INTO user_quiz_history
                    (id, quiz_id, set_id, user_id, notebook_id, user_answer,
                     correct_answer, is_correct, time_spent_seconds, attempt_number,
                     judge_status, judge_verdict, judge_reason, created_at)
                VALUES (:id, :quiz_id, :set_id, :user_id, :notebook_id, '我的答案',
                        :ref, :ok, 3, :attempt,
                        :status, :verdict, :reason,
                        now() - make_interval(secs => :age))
                """
            ),
            {
                "id": history_id,
                "quiz_id": uuid.UUID(quiz_id),
                "set_id": uuid.UUID(seed["set_id"]),
                "user_id": seed["user"],
                "notebook_id": uuid.UUID(seed["notebook_id"]),
                "ref": _REFERENCE,
                "ok": is_correct,
                "attempt": attempt,
                "status": judge_status,
                "verdict": judge_verdict,
                "reason": judge_reason,
                "age": age_seconds,
            },
        )
        await session.commit()
    return history_id


async def _row(db, history_id) -> dict:
    rows = await fetch_all(
        db,
        "SELECT is_correct, judge_status, judge_verdict, judge_reason"
        " FROM user_quiz_history WHERE id = :id",
        {"id": history_id},
    )
    return dict(rows[0]) if rows else {}


async def _latest_history_id(db, user: str, quiz_id: str) -> uuid.UUID:
    rows = await fetch_all(
        db,
        "SELECT id FROM user_quiz_history WHERE user_id = :uid AND quiz_id = :qid"
        " ORDER BY attempt_number DESC LIMIT 1",
        {"uid": user, "qid": uuid.UUID(quiz_id)},
    )
    return rows[0]["id"]


def _verdict_json(
    verdict: str, covered=(), missing=(), reason: str = "说明",
) -> str:
    return json.dumps(
        {
            "verdict": verdict,
            "user_value": None,
            "reference_value": None,
            "covered": list(covered),
            "missing": list(missing),
            "reason": reason,
        },
        ensure_ascii=False,
    )


class _StubJudge:
    """判卷模型替身：回一段固定正文，或抛异常，或**挂住**到测试放行。"""

    def __init__(self, reply) -> None:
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
            # 上限 30s：用例挂了也不会把线程池永远占住
            self.release.wait(30)
            reply = _verdict_json("correct", ["短作业优先"], [], "答到了")
        if isinstance(reply, BaseException):
            raise reply
        return reply, "stop"


class _RecordingLogger:
    """记录 structlog 事件名的替身（本仓库的 structlog 直接写 stdout，caplog 收不到）。"""

    def __init__(self) -> None:
        self.events: list[tuple[str, str, dict]] = []

    def _record(self, level: str, event: str, **kwargs) -> None:
        self.events.append((level, event, kwargs))

    def debug(self, event, **kwargs):
        self._record("debug", event, **kwargs)

    def info(self, event, **kwargs):
        self._record("info", event, **kwargs)

    def warning(self, event, **kwargs):
        self._record("warning", event, **kwargs)

    def error(self, event, **kwargs):
        self._record("error", event, **kwargs)

    def names(self) -> list[str]:
        return [event for _, event, _ in self.events]


def _use(monkeypatch, stub) -> None:
    monkeypatch.setattr(judge_module, "get_chat_client", lambda: stub)


async def _submit(db, seed: dict, quiz_id: str, answer: str = "短作业优先") -> dict:
    return await QuizSubmissionService(session_factory=db).submit_answer(
        notebook_id=seed["notebook_id"],
        quiz_id=quiz_id,
        quiz_type="material_quiz",
        user_id=seed["user"],
        user_answer=answer,
        time_spent_seconds=3,
    )


async def _release_and_settle(stub: _StubJudge) -> None:
    stub.release.set()
    await settle_judge()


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


# ==========================================================================
# §6.1 提交与后台（#1–#6）
# ==========================================================================


@pytest.mark.asyncio
async def test_1_submit_does_not_wait_for_the_judge(db, monkeypatch):
    """#1：桩卡 5 秒 → 提交仍在 200ms 内返回，`pending`，判卷三项全 None。

    这是整条改动的意义：判卷最长 10s，把它挂在 HTTP 请求上，用户点一次要等 10 秒。
    """
    seed = await _seed(db)
    quiz_id = await _add_quiz(db, set_id=seed["set_id"], slot=0)
    stub = _StubJudge(_BLOCK)
    _use(monkeypatch, stub)
    try:
        started = time.monotonic()
        result = await _submit(db, seed, quiz_id)
        elapsed = time.monotonic() - started

        assert elapsed < 0.2, f"提交等了 {elapsed:.2f}s，判卷还在请求路径上"
        assert result["judge_status"] == "pending"
        assert result["is_correct"] is None
        assert result["judge_verdict"] is None
        assert result["judge_reason"] is None
        assert result["correct_answer"] is None
        assert result["quiz"]["explanation"] is None
        # 后台任务真的排上了（否则「不等」只是把判卷弄丢了）
        assert await asyncio.to_thread(stub.entered.wait, 10), "后台任务没有走到判卷"
    finally:
        await _release_and_settle(stub)
        await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_2_judge_result_lands_in_db_after_settle(db, monkeypatch):
    """#2：提交后 `settle_judge()` → 库里是 done，对错 / 三档 / 理由齐全。

    **不轮询**：`wait_judge_tasks()` 等到任务真结束才返回，所以这条不会 flaky。
    """
    seed = await _seed(db)
    quiz_id = await _add_quiz(db, set_id=seed["set_id"], slot=0)
    stub = _StubJudge(_verdict_json("correct", ["短作业优先"], [], "答到了"))
    _use(monkeypatch, stub)
    try:
        submitted = await _submit(db, seed, quiz_id)
        # 提交那一刻还没判（否则这条只是在验同步判卷），结论是后台任务写的
        assert submitted["judge_status"] == "pending"
        assert submitted["judge_verdict"] is None
        await settle_judge()

        row = await _row(db, await _latest_history_id(db, seed["user"], quiz_id))
        assert row["judge_status"] == "done"
        assert row["is_correct"] is True
        assert row["judge_verdict"] == "correct"
        assert row["judge_reason"] == "答到了"
        assert stub.calls == 1
    finally:
        await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_3_pending_set_holds_a_strong_reference(db, monkeypatch):
    """#3：`_pending` 在完成前含该 task、之后不含；弱引用在在飞期间仍指向它。

    **这条证明的是「集合是强引用持有者」，不是 GC 行为**：用例自己持着 `task`，
    所以 GC 永远收不走它——测「弱引用还活着」只能说明「有人引用」，而那个「有人」
    正是 `_pending`（asyncio 自己只保留弱引用）。
    """
    seed = await _seed(db)
    quiz_id = await _add_quiz(db, set_id=seed["set_id"], slot=0)
    stub = _StubJudge(_BLOCK)
    _use(monkeypatch, stub)
    try:
        await _submit(db, seed, quiz_id)
        assert await asyncio.to_thread(stub.entered.wait, 10), "后台任务没有走到判卷"

        tasks = judge_scheduler.pending_tasks()
        assert len(tasks) == 1, tasks
        task = tasks[0]
        import weakref

        assert weakref.ref(task)() is task
        assert not task.done()

        await _release_and_settle(stub)
        assert judge_scheduler.pending_tasks() == ()
        assert task.done()
    finally:
        await _release_and_settle(stub)
        await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_4_non_judge_exception_also_lands_failed(db, monkeypatch):
    """#4：判卷执行体里抛出别的异常 → 行落 `failed`，日志有 `judge_task_crashed`。

    只接 `JudgeUnavailable` 的话，一个代码 bug 就是一片幽灵 pending：没有任何日志，
    用户要等 60 秒看到「判卷可能卡住了」才知道出事了。

    桩必须抛在 `judge_answer` **之外**：模型客户端那层的异常已经被翻译成
    `JudgeUnavailable`（`quiz_judge_service` 的既有契约），这里要盖的是「翻译层之后
    的代码 bug」——直接替掉 `judge_answer` 本身。
    """
    seed = await _seed(db)
    quiz_id = await _add_quiz(db, set_id=seed["set_id"], slot=0)

    async def _explode(**_kwargs):
        raise RuntimeError("判卷链路里的代码 bug")

    monkeypatch.setattr("services.quiz_submission_service.judge_answer", _explode)
    recorder = _RecordingLogger()
    monkeypatch.setattr("services.quiz_submission_service.logger", recorder)
    try:
        await _submit(db, seed, quiz_id)
        await settle_judge()

        row = await _row(db, await _latest_history_id(db, seed["user"], quiz_id))
        assert row["judge_status"] == "failed"
        assert row["is_correct"] is None
        assert row["judge_verdict"] is None
        assert "判卷失败" in (row["judge_reason"] or "")
        assert "judge_task_crashed" in recorder.names(), recorder.events
    finally:
        await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_5_holding_condition_does_not_overwrite_a_finished_row(db, monkeypatch):
    """#5：判卷在飞时行被别人改成 done → 回写 `rowcount=0`，不覆盖那个结论。

    持有条件是 `WHERE id=:id AND judge_status='pending'`（契约 4）：丢了它，一个慢
    判卷回来会把用户看到的结论改成自己的。
    """
    seed = await _seed(db)
    quiz_id = await _add_quiz(db, set_id=seed["set_id"], slot=0)
    stub = _StubJudge(_BLOCK)
    _use(monkeypatch, stub)
    recorder = _RecordingLogger()
    monkeypatch.setattr("services.quiz_submission_service.logger", recorder)
    try:
        await _submit(db, seed, quiz_id)
        assert await asyncio.to_thread(stub.entered.wait, 10)
        history_id = await _latest_history_id(db, seed["user"], quiz_id)

        # 别人（另一个请求 / 一次重判）先把这一行写成终态
        async with db() as session:
            await session.execute(
                text(
                    "UPDATE user_quiz_history SET judge_status='done',"
                    " is_correct=true, judge_reason='别人的结论' WHERE id = :id"
                ),
                {"id": history_id},
            )
            await session.commit()

        await _release_and_settle(stub)

        row = await _row(db, history_id)
        assert row["judge_status"] == "done"
        assert row["judge_reason"] == "别人的结论", "回写盖掉了别人的结论"
        assert "quiz_judge_write_skipped" in recorder.names(), recorder.events
    finally:
        await _release_and_settle(stub)
        await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_6_detail_is_readable_while_judging(db, monkeypatch, tmp_path):
    """#6：判卷挂起期间，`GET /quiz-sets/{id}` 在 0.5s 内成功并读到 `pending`。

    **不用 `pool.checkedout()`**（那是全局池，测试自己的 session 也在里面，数出来
    的东西说明不了问题）。用的是用户能观测到的量：请求能不能在判卷期间返回。
    连接池缩到 1 条，判卷只要还攥着连接，这个请求就只能等 pool_timeout（5s）。
    """
    from notebook_test_utils import make_client

    seed = await _seed(db)
    quiz_id = await _add_quiz(db, set_id=seed["set_id"], slot=0)
    stub = _StubJudge(_BLOCK)

    async with _bounded_pool(pool_size=1) as (engine, factory):
        _use(monkeypatch, stub)
        await QuizSubmissionService(session_factory=factory).submit_answer(
            notebook_id=seed["notebook_id"],
            quiz_id=quiz_id,
            quiz_type="material_quiz",
            user_id=seed["user"],
            user_answer="短作业优先",
            time_spent_seconds=3,
        )
        assert await asyncio.to_thread(stub.entered.wait, 10), "后台任务没有走到判卷"
        try:
            async with make_client(monkeypatch, factory, tmp_path / "store") as (client, *_):
                detail = await asyncio.wait_for(
                    client.get(
                        f"/api/quiz-sets/{seed['set_id']}",
                        headers=headers_for(seed["user"]),
                    ),
                    timeout=0.5,
                )
            assert detail.status_code == 200, detail.text
            quiz = next(
                item for item in detail.json()["quizzes"] if item["id"] == quiz_id
            )
            assert quiz["latest_attempt"]["judge_status"] == "pending"
            assert quiz["latest_attempt"]["stale"] is False
        finally:
            await _release_and_settle(stub)
        assert engine.pool.checkedout() == 0

    await cleanup_user(db, seed["user"])


# ==========================================================================
# §6.2 详情与统计（#7–#11）
# ==========================================================================


@pytest.mark.asyncio
async def test_7_pending_row_is_visible_in_detail(db, monkeypatch, tmp_path):
    """#7：提交后立刻查详情 → `latest_attempt.judge_status == 'pending'`。

    这正是「面板要能显示判卷中」的数据来源：详情把它过滤掉（Q5b 的口径），界面就
    只能退回表单，用户会以为没提交上。
    """
    from notebook_test_utils import make_client

    seed = await _seed(db)
    quiz_id = await _add_quiz(db, set_id=seed["set_id"], slot=0)
    stub = _StubJudge(_BLOCK)
    _use(monkeypatch, stub)
    try:
        async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
            submitted = await client.post(
                f"/api/notebooks/{seed['notebook_id']}/quizzes/{quiz_id}/submit",
                json={"user_answer": "短作业优先", "time_spent_seconds": 3},
                params={"quiz_type": "material_quiz"},
                headers=headers_for(seed["user"]),
            )
            assert submitted.status_code == 200, submitted.text
            assert submitted.json()["judge_status"] == "pending"

            detail = await client.get(
                f"/api/quiz-sets/{seed['set_id']}", headers=headers_for(seed["user"])
            )

        quiz = next(item for item in detail.json()["quizzes"] if item["id"] == quiz_id)
        attempt = quiz["latest_attempt"]
        assert attempt["judge_status"] == "pending"
        assert attempt["is_correct"] is None
        assert attempt["judge_verdict"] is None
        # 还没判：参考答案一个字都不给（与判对同一口径）
        assert attempt["correct_answer"] is None
        assert quiz["explanation"] is None
    finally:
        await _release_and_settle(stub)
        await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_8_failed_row_is_visible_and_stale(db, monkeypatch, tmp_path):
    """#8：判卷失败后刷新 → `judge_status='failed'` + `stale`。

    失败的行必须能从详情读回来（Q5b 时它被 `done` 过滤掉了）：用户刷新一下就不该
    失去「重判」这个入口。
    """
    from notebook_test_utils import make_client

    seed = await _seed(db)
    quiz_id = await _add_quiz(db, set_id=seed["set_id"], slot=0)
    _use(monkeypatch, _StubJudge(RuntimeError("模型挂了")))
    try:
        await _submit(db, seed, quiz_id)
        await settle_judge()

        async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
            detail = await client.get(
                f"/api/quiz-sets/{seed['set_id']}", headers=headers_for(seed["user"])
            )

        quiz = next(item for item in detail.json()["quizzes"] if item["id"] == quiz_id)
        attempt = quiz["latest_attempt"]
        assert attempt["judge_status"] == "failed"
        # failed 的行没有人在接着判它 → 滞留给 true（界面据此给「重判」）
        assert attempt["stale"] is True
        assert attempt["is_correct"] is None
        assert attempt["correct_answer"] is None
    finally:
        await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_9_stats_do_not_wobble_while_judging(db):
    """#9：一题 done 对、一题 pending → `attempted == 1`、`accuracy == 1.0`。

    **这是契约，不是测试**：`_set_stats` 必须按 done 投影算。按「最后一次作答」算的话，
    用户重答一次就会在判卷的几秒里看到正确率掉下去再弹回来。
    """
    seed = await _seed(db)
    done_quiz = await _add_quiz(db, set_id=seed["set_id"], slot=0, question="已判的题")
    pending_quiz = await _add_quiz(db, set_id=seed["set_id"], slot=1, question="正在判的题")
    try:
        await _answer(
            db, seed, done_quiz, judge_status="done", judge_verdict="correct", is_correct=True
        )
        await _answer(db, seed, pending_quiz, judge_status="pending")

        detail = await QuizSetService(session_factory=db).detail(seed["set_id"], seed["user"])
        stats = detail["stats"]
        assert stats["attempted"] == 1
        assert stats["correct"] == 1
        assert stats["accuracy"] == 1.0
        # 正在判的那题单独报，不进分母
        assert stats["judging"] == 1
        assert stats["unjudged"] == 0
    finally:
        await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_10_judging_and_unjudged_are_separate(db):
    """#10：在飞 pending → `judging == 1` / `unjudged == 0`；失败 → 反过来。

    合成一个数的话，每次提交都会把正常在飞的那 2–10 秒闪成一次「未判」警报。
    """
    seed = await _seed(db)
    live = await _add_quiz(db, set_id=seed["set_id"], slot=0, question="正在判的题")
    broken = await _add_quiz(db, set_id=seed["set_id"], slot=1, question="没判出来的题")
    try:
        await _answer(db, seed, live, judge_status="pending")
        detail = await QuizSetService(session_factory=db).detail(seed["set_id"], seed["user"])
        assert detail["stats"]["judging"] == 1
        assert detail["stats"]["unjudged"] == 0

        # 同一套里再放一题判卷失败
        await _answer(db, seed, broken, judge_status="failed")
        detail = await QuizSetService(session_factory=db).detail(seed["set_id"], seed["user"])
        assert detail["stats"]["judging"] == 1
        assert detail["stats"]["unjudged"] == 1

        # 把「正在判」那题推到滞留（DB 时钟往回 120 秒）→ 它从 judging 挪到 unjudged
        async with db() as session:
            await session.execute(
                text(
                    "UPDATE user_quiz_history"
                    " SET created_at = now() - make_interval(secs => 120)"
                    " WHERE quiz_id = :qid"
                ),
                {"qid": uuid.UUID(live)},
            )
            await session.commit()
        detail = await QuizSetService(session_factory=db).detail(seed["set_id"], seed["user"])
        assert detail["stats"]["judging"] == 0
        assert detail["stats"]["unjudged"] == 2
    finally:
        await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_11_answered_means_has_a_conclusion(db):
    """#11：`answered` 的语义是「有结论」，不是「提交过」。

    响应里没有 `answered` 这个字段：它对外的唯一表现是**解析给不给**（
    `_quiz_item` 的 `reveals_explanation(answered=…)`）。所以这里直接验那两个出口：
    pending 的作答不给解析，done 的作答给。
    """
    from storage.models import Quiz

    seed = await _seed(db)
    quiz_id = await _add_quiz(
        db,
        set_id=seed["set_id"],
        slot=0,
        quiz_type="single_choice",
        options=_OPTIONS,
        explanation="SJF 的平均等待时间最小。",
    )
    try:
        attempt = {
            "user_answer": "短作业优先",
            "correct_answer": None,
            "is_correct": None,
            "judge_status": "pending",
            "judge_verdict": None,
            "judge_reason": None,
            "attempt_number": 1,
            "created_at": "2026-11-28T00:00:00+00:00",
            "stale": False,
        }
        async with db() as session:
            quiz = await session.get(Quiz, uuid.UUID(quiz_id))
            from services.quiz_set_service import _quiz_item

            pending_item = _quiz_item(quiz, dict(attempt))
            done_item = _quiz_item(
                quiz,
                {**attempt, "is_correct": True, "judge_status": "done", "judge_verdict": "correct"},
            )

        # 提交过但没结论：解析不给（否则等于提前交代答案）
        assert pending_item["latest_attempt"] is not None
        assert pending_item["explanation"] is None
        # 有结论：照旧给
        assert done_item["explanation"] == "SJF 的平均等待时间最小。"
    finally:
        await cleanup_user(db, seed["user"])


# ==========================================================================
# §6.3 互斥（#12–#15）
# ==========================================================================


@pytest.mark.asyncio
async def test_12_fresh_pending_regrade_is_409(db, monkeypatch, tmp_path):
    """#12：`created_at=now()` 的 pending → 409，且**不调模型**。"""
    from notebook_test_utils import make_client

    seed = await _seed(db)
    quiz_id = await _add_quiz(db, set_id=seed["set_id"], slot=0)
    stub = _StubJudge(_verdict_json("correct", [], [], "不该被调到"))
    _use(monkeypatch, stub)
    try:
        await _answer(db, seed, quiz_id, judge_status="pending")
        async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
            resp = await client.post(
                f"/api/quiz-sets/{seed['set_id']}/quizzes/{quiz_id}/regrade",
                headers=headers_for(seed["user"]),
            )

        assert resp.status_code == 409, resp.text
        # 统一错误体：{"code", "message", "trace_id"}（middleware/error_handler.py）
        assert "正在判卷" in resp.json()["message"]
        assert stub.calls == 0
    finally:
        await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_13_stale_pending_can_be_regraded(db, monkeypatch, tmp_path):
    """#13：`created_at` 往回 120 秒的 pending → 200，模型 1 次。

    滞留 pending 是「那一轮已经死了」的唯一形状，重判是它唯一的恢复入口。
    """
    from notebook_test_utils import make_client

    seed = await _seed(db)
    quiz_id = await _add_quiz(db, set_id=seed["set_id"], slot=0)
    stub = _StubJudge(_verdict_json("incorrect", [], ["短作业优先"], "答的是响应时间"))
    _use(monkeypatch, stub)
    try:
        history_id = await _answer(
            db, seed, quiz_id, judge_status="pending", age_seconds=120
        )
        async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
            resp = await client.post(
                f"/api/quiz-sets/{seed['set_id']}/quizzes/{quiz_id}/regrade",
                headers=headers_for(seed["user"]),
            )

        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["judge_status"] == "done"
        assert body["judge_verdict"] == "incorrect"
        assert body["correct_answer"] == _REFERENCE
        assert stub.calls == 1
        assert (await _row(db, history_id))["judge_status"] == "done"
    finally:
        await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_14_concurrent_regrade_calls_the_model_once(db, monkeypatch, tmp_path):
    """#14：两个并发请求打滞留 pending → `chat.calls == 1`，另一个 409。

    v1 的 CAS 设计下这条必红：`_claim_for_regrade` 的条件对滞留 pending 是 no-op
    （行已是 pending、两个 NULL 本来也是 NULL），两个请求都拿得到 claim、各调一次模型。
    互斥物因此换成 `judge_scheduler` 的在途集合。
    """
    from notebook_test_utils import make_client

    seed = await _seed(db)
    quiz_id = await _add_quiz(db, set_id=seed["set_id"], slot=0)
    stub = _StubJudge(_BLOCK)
    _use(monkeypatch, stub)
    try:
        await _answer(db, seed, quiz_id, judge_status="pending", age_seconds=120)
        async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
            headers = headers_for(seed["user"])
            url = f"/api/quiz-sets/{seed['set_id']}/quizzes/{quiz_id}/regrade"
            first, second = await asyncio.gather(
                client.post(url, headers=headers),
                client.post(url, headers=headers),
            )
            # 第一个请求正在模型里挂着：这时第二个必须已经 409 回了
            assert await asyncio.to_thread(stub.entered.wait, 10)
            stub.release.set()
            # 等第一个请求把结论写完（它自己会返回，不用轮询）
            await settle_judge()

        codes = sorted([first.status_code, second.status_code])
        assert codes == [200, 409], (first.text, second.text)
        assert stub.calls == 1, f"两个并发重判各调了一次模型：{stub.calls}"
    finally:
        stub.release.set()
        await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_15_serial_double_submit_judges_both_rows(db, monkeypatch):
    """#15：串行两次 → 两行 pending 各自判；撞唯一索引只记日志（既有 bug，本单不修）。

    前两段是正常路径（串行提交，两行各自判完）。第三段造撞车：真并发**无法确定性
    复现**（`attempt_number` 是 `MAX+1`，两次提交要正好在同一个窗口里算出同一个数），
    所以把「撞车」这一下换成在提交事务里注入一次 `IntegrityError`——验的仍然是那条
    us 关心的行为：**撞了要留一条 `quiz_attempt_conflict` 日志，并且不吞异常**。
    """
    seed = await _seed(db)
    quiz_id = await _add_quiz(db, set_id=seed["set_id"], slot=0)
    stub = _StubJudge(_verdict_json("correct", ["短作业优先"], [], "答到了"))
    _use(monkeypatch, stub)
    recorder = _RecordingLogger()
    monkeypatch.setattr("services.quiz_submission_service.logger", recorder)
    try:
        await _submit(db, seed, quiz_id, "短作业优先")
        await settle_judge()
        await _submit(db, seed, quiz_id, "短作业优先")
        await settle_judge()

        rows = await fetch_all(
            db,
            "SELECT attempt_number, judge_status FROM user_quiz_history"
            " WHERE user_id = :uid ORDER BY attempt_number",
            {"uid": seed["user"]},
        )
        assert [row["attempt_number"] for row in rows] == [1, 2]
        assert [row["judge_status"] for row in rows] == ["done", "done"]
    finally:
        await cleanup_user(db, seed["user"])

    # ---- 撞车那一下：把提交事务的 commit 换成抛 IntegrityError ---------------
    from sqlalchemy.exc import IntegrityError

    seed = await _seed(db)
    quiz_id = await _add_quiz(db, set_id=seed["set_id"], slot=0)
    try:
        @asynccontextmanager
        async def _conflicting_session():
            async with db() as session:
                real_commit = session.commit

                async def commit():
                    raise IntegrityError(
                        "INSERT INTO user_quiz_history ...",
                        {},
                        Exception("duplicate key uq_user_quiz_history_quiz_attempt"),
                    )

                session.commit = commit
                try:
                    yield session
                finally:
                    session.commit = real_commit

        service = QuizSubmissionService(session_factory=_conflicting_session)
        with pytest.raises(IntegrityError):
            await service.submit_answer(
                notebook_id=seed["notebook_id"],
                quiz_id=quiz_id,
                quiz_type="material_quiz",
                user_id=seed["user"],
                user_answer="短作业优先",
                time_spent_seconds=1,
            )
        assert "quiz_attempt_conflict" in recorder.names(), recorder.events
    finally:
        await cleanup_user(db, seed["user"])


# ==========================================================================
# §6.4 关停（#16–#17）
# ==========================================================================


@pytest.mark.asyncio
async def test_16_drain_leaves_nothing_behind(db, monkeypatch, capfd):
    """#16：判卷在飞时 `drain_judge_tasks()` → `_pending` 清空，无未采集异常。

    不 await 的旧写法里，任务带着未提交事务活到 `close_db()` 之后，日志里就是一批
    「Event loop is closed」。这里连 stdout 一起看：那条错误是 asyncio 打的。
    """
    seed = await _seed(db)
    quiz_id = await _add_quiz(db, set_id=seed["set_id"], slot=0)
    stub = _StubJudge(_BLOCK)
    _use(monkeypatch, stub)
    try:
        await _submit(db, seed, quiz_id)
        assert await asyncio.to_thread(stub.entered.wait, 10), "后台任务没有走到判卷"

        capfd.readouterr()  # 清掉此前的输出，只看关停这一段
        await judge_scheduler.drain_judge_tasks(timeout=5)

        assert judge_scheduler.pending_tasks() == ()
        # 取消之后这一行停在 pending（AGENTS.md 第 7 条的具名豁免）：没有结论，
        # 60 秒后用户能重判。它**不该**被写成「判卷失败」——我们并不知道结论
        row = await _row(db, await _latest_history_id(db, seed["user"], quiz_id))
        assert row["judge_status"] == "pending"
        assert "Event loop is closed" not in capfd.readouterr().out
    finally:
        stub.release.set()
        await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_17_drain_has_a_timeout(db, monkeypatch):
    """#17：桩永不返回 → `drain(timeout=0.5)` 1 秒内返回，不挂死。

    卡住的模型调用在别的线程里，取消只是把等待中的任务结束掉，所以 drain 自己不会
    被那个线程拖住。
    """
    seed = await _seed(db)
    quiz_id = await _add_quiz(db, set_id=seed["set_id"], slot=0)
    # 永不放行的桩（release 只在收尾设一次），与 #16 的区别是「它真的不返回」
    stub = _StubJudge(_BLOCK)
    _use(monkeypatch, stub)
    try:
        await _submit(db, seed, quiz_id)
        assert await asyncio.to_thread(stub.entered.wait, 10)

        # 先确认「真的有一个任务在飞」：没有它，drain 立刻返回也能满足下面的断言，
        # 那测的是「没任务时不挂」，不是「有任务时收得干净」
        assert len(judge_scheduler.pending_tasks()) == 1

        started = time.monotonic()
        await judge_scheduler.drain_judge_tasks(timeout=0.5)
        elapsed = time.monotonic() - started

        assert elapsed < 1.0, f"drain 挂了 {elapsed:.2f}s"
        assert judge_scheduler.pending_tasks() == ()
    finally:
        stub.release.set()
        await cleanup_user(db, seed["user"])


# ==========================================================================
# §6.6 不回归（#22）
# ==========================================================================


@pytest.mark.asyncio
async def test_22_choice_questions_stay_synchronous(db, monkeypatch):
    """#22：选择题仍当场判完：不排后台任务、`judge_status='done'`、模型 0 次。"""
    seed = await _seed(db)
    quiz_id = await _add_quiz(
        db,
        set_id=seed["set_id"],
        slot=0,
        quiz_type="single_choice",
        options=_OPTIONS,
        explanation="SJF 的平均等待时间最小。",
    )
    stub = _StubJudge(_verdict_json("incorrect", [], [], "不该被调到"))
    _use(monkeypatch, stub)
    try:
        result = await QuizSubmissionService(session_factory=db).submit_answer(
            notebook_id=seed["notebook_id"],
            quiz_id=quiz_id,
            quiz_type="material_quiz",
            user_id=seed["user"],
            user_answer=_OPTIONS[1],
            time_spent_seconds=2,
            option_index=1,
        )

        assert result["judge_status"] == "done"
        assert result["is_correct"] is True
        assert result["judge_verdict"] == "correct"
        assert result["correct_answer"] == _REFERENCE
        assert result["quiz"]["explanation"] == "SJF 的平均等待时间最小。"
        assert stub.calls == 0, "选择题有标准答案，不该买一次模型调用"
        assert judge_scheduler.pending_tasks() == (), "选择题不该排后台任务"
    finally:
        await cleanup_user(db, seed["user"])
