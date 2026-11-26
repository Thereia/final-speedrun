"""出题 worker 的关停路径（R4 验收，真实 PostgreSQL）。

LLM 全在进程内替掉（`_StubGeneration`），一条网络请求都不发。钉住施工单 §3 的
六行，每行的「改前红」在施工报告里贴了原始输出：

1. 取消时按**产物行数**落终态（有产物 → `partial`，0 产物 → `failed`），
   不再把卡留在 `running`；
2. 取消期间**再取消一次**，终态仍然写入（`asyncio.shield` 让内层那次
   「读一次 + 写一次」跑完）；
3. `shutdown()` 的等待有上限：一条不响应取消的管线 10 秒后记 `forced` 并返回；
4. 三条正常管线 → 返回时没有一张 `running`，日志 `drained=3`；
5. 收尾之后那张卡不会被下一次收敛回收。

用例自己排期（`worker.schedule`）而不是直调 `process_quiz_set`：关停只认
`_jobs` 一个集合，接口排期的任务也在里面，绕开它测不到真实路径。
"""

from __future__ import annotations

import asyncio
import contextlib
import time
import uuid

import pytest

from notebook_test_utils import (
    cleanup_user,
    db_available,
    fetch_all,
    fetch_scalar,
    make_db,
    requires_db,
    unique_user,
)
from domain import QUIZ_SET_FAILED, QUIZ_SET_PARTIAL, QUIZ_SET_RUNNING
from services.notebook_service import NotebookService
from services.quiz_set_service import QuizSetService
from workers.quiz_generation_worker import QuizGenerationWorker

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not db_available(), reason="需要真实 PostgreSQL（终态与租约要看真约束）"
    ),
]


class _RecordingLogger:
    """记录 structlog 事件名与字段的替身。

    本仓库的 structlog 走 `PrintLoggerFactory`（直接写 stdout），不过 stdlib
    logging，`caplog` 抓不到——与 `test_quiz_set_lease.py` 里那份同形。
    """

    def __init__(self) -> None:
        self.events: list[tuple[str, str, dict]] = []

    def _record(self, level: str, event: str, kwargs: dict) -> None:
        self.events.append((level, event, kwargs))

    def debug(self, event, **kwargs):
        self._record("debug", event, kwargs)

    def info(self, event, **kwargs):
        self._record("info", event, kwargs)

    def warning(self, event, **kwargs):
        self._record("warning", event, kwargs)

    def error(self, event, **kwargs):
        self._record("error", event, kwargs)

    def names(self) -> list[str]:
        return [event for _, event, _ in self.events]

    def fields(self, event: str) -> dict:
        return [fields for _, name, fields in self.events if name == event][0]


class _StubGeneration:
    """按剧本出题：前 `filled` 次真写一行产物，之后的每一次调用都卡住不动。

    卡住点在 `generate_quiz_with_verification` 的 await 上，正是管线「在途」的
    样子：`task.cancel()` 就从这里抛进 `_run_pipeline`。`ignore_cancel=True` 时
    把取消吞掉继续等，模拟「卡在不可取消的同步调用里」那条安定不了的任务。
    """

    def __init__(self, session_factory, filled: int = 0) -> None:
        self._session = session_factory
        self.filled = filled
        self.calls = 0
        self.ignore_cancel = False
        self.stuck = asyncio.Event()
        self.release = asyncio.Event()

    async def generate_quiz_with_verification(
        self,
        set_id: str,
        difficulty: str,
        session_id: str | None = None,
        slot: int | None = None,
        **_: object,
    ) -> dict | None:
        self.calls += 1
        if self.calls > self.filled:
            self.stuck.set()
            while not self.release.is_set():
                try:
                    await asyncio.sleep(0.05)
                except asyncio.CancelledError:
                    if not self.ignore_cancel:
                        raise
            return None

        quiz_id = uuid.uuid4()
        question = f"第 {self.calls} 次生成出来的题"
        from sqlalchemy import text

        async with self._session() as session:
            await session.execute(
                text(
                    """
                    INSERT INTO quizzes (id, set_id, slot, question, correct_answer, difficulty)
                    VALUES (:id, :set_id, :slot, :q, '答案', :d)
                    """
                ),
                {
                    "id": quiz_id,
                    "set_id": uuid.UUID(set_id),
                    "slot": slot,
                    "q": question,
                    "d": difficulty,
                },
            )
            await session.commit()
        return {
            "id": str(quiz_id),
            "set_id": set_id,
            "slot": slot,
            "question": question,
            "correct_answer": "答案",
            "difficulty": difficulty,
            "options": None,
        }


class _GatedFinish:
    """包住真服务的 `finish`：进闸前先打一个信号，闸开之前一直挂着。

    用途只有一个：让「第二次取消」正好落在写终态**途中**。这是 shield 存在的
    全部理由——实测（改前）两次取消会让事务回滚、卡留在 running。
    """

    def __init__(self, inner: QuizSetService) -> None:
        self._inner = inner
        self.entered = asyncio.Event()
        self.gate = asyncio.Event()

    def __getattr__(self, name: str):
        return getattr(self._inner, name)

    async def finish(self, set_id: str, **kwargs) -> bool:
        self.entered.set()
        await self.gate.wait()
        return await self._inner.finish(set_id, **kwargs)


async def _notebook(db, user: str) -> str:
    return (
        await NotebookService(session_factory=db).create(
            user_id=user, title="关停"
        )
    )["notebook_id"]


async def _set(db, sets: QuizSetService, notebook_id: str, user: str, count: int) -> str:
    created = await sets.create(
        notebook_id=notebook_id,
        user_id=user,
        requested_count=count,
        difficulty="medium",
    )
    return created["id"]


async def _row(db, set_id: str) -> dict:
    return (
        await fetch_all(
            db,
            "SELECT status, error_message, generated_count, "
            "(lease_expires_at < now()) AS lease_expired "
            "FROM quiz_sets WHERE id = :id",
            {"id": uuid.UUID(set_id)},
        )
    )[0]


async def _quiz_count(db, set_id: str) -> int:
    return await fetch_scalar(
        db, "SELECT COUNT(*) FROM quizzes WHERE set_id = :id", {"id": uuid.UUID(set_id)}
    )


def _point_module_entry_at(worker: QuizGenerationWorker, monkeypatch) -> None:
    """`schedule()` 按模块属性取 `process_quiz_set`：指到本用例的 worker 上。

    不指的话会拿到全局单例（它连全局引擎，绑在别的事件循环上）。
    """
    from workers import quiz_generation_worker as worker_module

    async def _process(set_id: str) -> None:
        await worker.process_quiz_set(set_id)

    monkeypatch.setattr(worker_module, "process_quiz_set", _process)


def _scheduled_task(worker: QuizGenerationWorker) -> asyncio.Task:
    (task,) = worker._jobs
    return task


# --------------------------------------------------------------------------
# 取消写终态（c1）
# --------------------------------------------------------------------------


@requires_db
@pytest.mark.asyncio
async def test_cancel_writes_partial_when_some_quizzes_exist(monkeypatch):
    """5 道里出到 2 道时关停 → partial，error_message 说清是服务关停。

    改前：`_run_pipeline` 没有 `except CancelledError`，取消什么都不写，卡停在
    `running` 等下一个进程按租约过期回收（白烧一轮额度）。
    """
    user = unique_user("t_qw_stop_partial")
    async with make_db() as db:
        try:
            sets = QuizSetService(session_factory=db)
            set_id = await _set(db, sets, await _notebook(db, user), user, 5)
            stub = _StubGeneration(db, filled=2)
            worker = QuizGenerationWorker(session_factory=db, sets=sets, generation=stub)
            _point_module_entry_at(worker, monkeypatch)

            worker.schedule(set_id)
            await asyncio.wait_for(stub.stuck.wait(), 10)
            assert await _quiz_count(db, set_id) == 2

            await asyncio.wait_for(worker.shutdown(), 20)

            assert await _quiz_count(db, set_id) == 2
            row = await _row(db, set_id)
            assert row["status"] == QUIZ_SET_PARTIAL
            assert "服务关停" in row["error_message"]
            assert row["generated_count"] == 2
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_cancel_writes_failed_when_nothing_generated(monkeypatch):
    """一道题都没出就被关停 → failed（不是 interrupted：那条来路属于 R2 的回收判死）。

    代价写在施工单里：0 产物落 `failed` 会让下次启动自动重试一次——部署重启时
    这正是想要的，代价是可能白烧一次额度。
    """
    user = unique_user("t_qw_stop_failed")
    async with make_db() as db:
        try:
            sets = QuizSetService(session_factory=db)
            set_id = await _set(db, sets, await _notebook(db, user), user, 2)
            stub = _StubGeneration(db, filled=0)
            worker = QuizGenerationWorker(session_factory=db, sets=sets, generation=stub)
            _point_module_entry_at(worker, monkeypatch)

            worker.schedule(set_id)
            await asyncio.wait_for(stub.stuck.wait(), 10)

            await asyncio.wait_for(worker.shutdown(), 20)

            row = await _row(db, set_id)
            assert row["status"] == QUIZ_SET_FAILED
            assert "服务关停" in row["error_message"]
            assert await _quiz_count(db, set_id) == 0
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_second_cancel_does_not_lose_the_terminal_write(monkeypatch):
    """写终态途中再来一次取消 → 终态照样落库（shield 让内层跑完），无未捕获异常。

    `finish` 是「读一次 + 写一次」两次数据库往返。没有 shield 时第二次 cancel
    打断在读与写之间，事务回滚，卡留在 running；外层的 `suppress` 又把异常吞掉，
    于是完全没有痕迹。
    """
    user = unique_user("t_qw_stop_shield")
    async with make_db() as db:
        try:
            from workers import quiz_generation_worker as worker_module

            sets = QuizSetService(session_factory=db)
            gated = _GatedFinish(sets)
            set_id = await _set(db, sets, await _notebook(db, user), user, 1)
            stub = _StubGeneration(db, filled=0)
            worker = QuizGenerationWorker(
                session_factory=db, sets=gated, generation=stub
            )
            _point_module_entry_at(worker, monkeypatch)
            recorder = _RecordingLogger()
            monkeypatch.setattr(worker_module, "logger", recorder)

            worker.schedule(set_id)
            task = _scheduled_task(worker)
            await asyncio.wait_for(stub.stuck.wait(), 10)

            # 第一次取消：抛进管线，取消路径开始写终态，卡在闸前
            task.cancel()
            # 第二次取消：正好落在「读一次」与「写一次」之间
            await asyncio.wait_for(gated.entered.wait(), 10)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait_for(task, 10)
            assert task.cancelled()

            # 闸开，让被 shield 保护的内层把终态写完；shutdown 等它落地
            gated.gate.set()
            await asyncio.wait_for(worker.shutdown(), 20)

            row = await _row(db, set_id)
            assert row["status"] == QUIZ_SET_FAILED
            assert "服务关停" in row["error_message"]
            # 取消不是崩溃：兜底那条路一次都不该走
            assert "quiz_set_pipeline_crashed" not in recorder.names()
            assert "quiz_set_generation_crashed" not in recorder.names()
        finally:
            await cleanup_user(db, user)


# --------------------------------------------------------------------------
# 等待有上限（c2）
# --------------------------------------------------------------------------


@requires_db
@pytest.mark.asyncio
async def test_shutdown_wait_is_bounded_and_reports_forced(monkeypatch):
    """一条不响应取消的管线 → `shutdown()` 约 10 秒后返回，记 forced 并置租约过期。

    改前 `await asyncio.gather(*_jobs)` 没有上限，这条用例直接超时（红）。

    为什么要真等 10 秒：c2 的上限就是 10 秒，把它缩成 0.1 秒测的是另一条代码。
    """
    user = unique_user("t_qw_stop_forced")
    async with make_db() as db:
        try:
            from workers import quiz_generation_worker as worker_module

            sets = QuizSetService(session_factory=db)
            set_id = await _set(db, sets, await _notebook(db, user), user, 1)
            stub = _StubGeneration(db, filled=0)
            stub.ignore_cancel = True
            worker = QuizGenerationWorker(session_factory=db, sets=sets, generation=stub)
            _point_module_entry_at(worker, monkeypatch)
            recorder = _RecordingLogger()
            monkeypatch.setattr(worker_module, "logger", recorder)

            worker.schedule(set_id)
            task = _scheduled_task(worker)
            await asyncio.wait_for(stub.stuck.wait(), 10)

            started = time.monotonic()
            # 关停跑在自己的任务里，这里只「等」不「取消它」：改前的 shutdown 永不
            # 返回，而 `wait_for` 超时会把测试任务自己挂死（等 gather 取消完才走）。
            shutdown_task = asyncio.create_task(worker.shutdown())
            try:
                await asyncio.wait([shutdown_task], timeout=20)
                elapsed = time.monotonic() - started
                assert shutdown_task.done(), (
                    f"shutdown() 20 秒内没返回（实测 {elapsed:.1f}s）"
                )
                assert 9 <= elapsed <= 13, f"drain 上限不是 10 秒：实测 {elapsed:.1f}s"
                forced = recorder.fields("quiz_worker_shutdown_forced")
                assert forced["set_id"] == set_id
                drained = recorder.fields("quiz_worker_shutdown_drained")
                assert (drained["drained"], drained["forced"]) == (0, 1)

                # 租约已置过期：卡还是 running，但下一个进程的第一轮收敛就能接手
                row = await _row(db, set_id)
                assert row["status"] == QUIZ_SET_RUNNING
                assert row["lease_expired"] is True
            finally:
                # 放它跑到底，别把未完成的任务留给下一条用例的事件循环
                stub.release.set()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await asyncio.wait([shutdown_task, task], timeout=15)
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_shutdown_drains_three_pipelines(monkeypatch):
    """三条在途管线 → 返回后没有一张 running，日志 `drained=3`、`forced` 不出现。

    改前也「等」，但等的是 gather 而没有终态写入，三条全停在 running（红）。
    """
    user = unique_user("t_qw_stop_drain")
    async with make_db() as db:
        try:
            from workers import quiz_generation_worker as worker_module

            sets = QuizSetService(session_factory=db)
            notebook_id = await _notebook(db, user)
            set_ids = [await _set(db, sets, notebook_id, user, 2) for _ in range(3)]
            stub = _StubGeneration(db, filled=0)  # 每次调用都卡住，直到被取消
            worker = QuizGenerationWorker(session_factory=db, sets=sets, generation=stub)
            _point_module_entry_at(worker, monkeypatch)
            recorder = _RecordingLogger()
            monkeypatch.setattr(worker_module, "logger", recorder)

            for set_id in set_ids:
                worker.schedule(set_id)
            for _ in range(200):
                await asyncio.sleep(0.02)
                if len(worker._leased) == 3:
                    break
            assert len(worker._leased) == 3, "三条管线没有同时在途"

            started = time.monotonic()
            await asyncio.wait_for(worker.shutdown(), 20)
            elapsed = time.monotonic() - started

            assert elapsed < 5, f"正常管线不该等满上限：{elapsed:.1f}s"
            drained = recorder.fields("quiz_worker_shutdown_drained")
            assert (drained["drained"], drained["forced"]) == (3, 0)
            assert "quiz_worker_shutdown_forced" not in recorder.names()
            for set_id in set_ids:
                row = await _row(db, set_id)
                assert row["status"] == QUIZ_SET_FAILED
                assert "服务关停" in row["error_message"]
            assert await sets.running_count(worker._owner) == 0
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_terminal_card_after_cancel_is_not_reclaimed(monkeypatch):
    """取消写完终态之后，同一次关停的 `expire_leases` 与下一轮收敛都不再动它。

    这是「下次启动不会误回收」的断言：回收/收尾的判据都带 `status = 'running'`，
    终态卡不在候选里，所以它不会被重跑一遍。
    """
    user = unique_user("t_qw_stop_settled")
    async with make_db() as db:
        try:
            sets = QuizSetService(session_factory=db)
            set_id = await _set(db, sets, await _notebook(db, user), user, 3)
            stub = _StubGeneration(db, filled=1)
            worker = QuizGenerationWorker(session_factory=db, sets=sets, generation=stub)
            _point_module_entry_at(worker, monkeypatch)

            worker.schedule(set_id)
            await asyncio.wait_for(stub.stuck.wait(), 10)
            await asyncio.wait_for(worker.shutdown(), 20)

            row = await _row(db, set_id)
            assert row["status"] == QUIZ_SET_PARTIAL

            # 共享真库：别处的过期 running 行也可能被这一轮捞到，只断言「本卡不在里面」
            reclaimed = await sets.reclaim_expired(lease_seconds=60, limit=3)
            assert set_id not in {str(item["id"]) for item in reclaimed}
            satisfied = await sets.finish_satisfied()
            assert set_id not in {str(item["id"]) for item in satisfied}
            assert (await _row(db, set_id))["status"] == QUIZ_SET_PARTIAL
        finally:
            await cleanup_user(db, user)
