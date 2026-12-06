
from __future__ import annotations

import asyncio
import contextlib
import uuid

import pytest

from domain import (
    QUIZ_SET_COMPLETED,
    QUIZ_SET_DISPATCHABLE,
    QUIZ_SET_INTERRUPTED,
    QUIZ_SET_PENDING,
    QUIZ_SET_RUNNING,
    QUIZ_SET_TRANSITIONS,
)
from notebook_test_utils import (
    cleanup_user,
    execute,
    fetch_all,
    make_db,
    requires_db,
    unique_user,
)
from test_quiz_set_worker import _StubGeneration


@pytest.mark.unit
def test_domain_covers_reclaim_edges():
    """回收产出的两条迁移边必须都在迁移表里，否则回收只能做「判死」。

    `reclaim_expired()` 直接写 status（不经过 transition），所以这张表是它唯一的
    「合法性检查」。少一条边，worker 会把库里写进一个状态机不认的状态。
    """
    assert (QUIZ_SET_RUNNING, QUIZ_SET_PENDING) in QUIZ_SET_TRANSITIONS
    assert (QUIZ_SET_RUNNING, QUIZ_SET_INTERRUPTED) in QUIZ_SET_TRANSITIONS


async def _fetch_one(db, sql: str, params: dict | None = None):
    return (await fetch_all(db, sql, params))[0]


async def _notebook(db, user: str) -> str:
    from modules.notebook.service import NotebookService

    return (
        await NotebookService(session_factory=db).create(
            user_id=user, title="租约"
        )
    )["notebook_id"]


async def _set(db, sets, notebook_id: str, user: str, **kwargs) -> str:
    created = await sets.create(
        notebook_id=notebook_id,
        user_id=user,
        requested_count=kwargs.pop("requested_count", 1),
        **kwargs,
    )
    return created["id"]


async def _status(db, set_id: str) -> str:
    row = await _fetch_one(
        db, "SELECT status FROM quiz_sets WHERE id = :id", {"id": uuid.UUID(set_id)}
    )
    return row["status"]


async def _claim(sets, set_id: str, owner: str = "test:1:aaaaaaaa") -> int:
    claim = await sets.claim(
        set_id, owner=owner, lease_seconds=60, auto_retry_limit=1
    )
    assert claim is not None, "这张卡本该可认领"
    return claim["lease_token"]


class _RecordingLogger:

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




@requires_db
@pytest.mark.asyncio
async def test_claim_is_single_winner():
    """同一张卡只养一个持有者；两次排期只跑一份缺额。

    第二条断言是**回归锁**（改前就绿）：`process_quiz_set` 的形状是「先认领，
    拿不到就返回」，所以连点两次不会跑出两个生成。它证明不了本次改动，但重构
    时丢了它会回退成「两次都跑」。
    """
    from modules.quiz.set_service import QuizSetService
    from workers.quiz_generation_worker import QuizGenerationWorker

    user = unique_user("t_lease_claim")
    async with make_db() as db:
        try:
            sets = QuizSetService(session_factory=db)
            set_id = await _set(
                db, sets, await _notebook(db, user), user, requested_count=2
            )

            first, second = await asyncio.gather(
                sets.claim(
                    set_id, owner="a:1:aaaaaaaa", lease_seconds=60, auto_retry_limit=1
                ),
                sets.claim(
                    set_id, owner="b:2:bbbbbbbb", lease_seconds=60, auto_retry_limit=1
                ),
            )
            winners = [claim for claim in (first, second) if claim is not None]
            assert len(winners) == 1
            assert winners[0]["lease_token"] == 1
            row = await _fetch_one(
                db,
                "SELECT status, lease_token, owner FROM quiz_sets WHERE id = :id",
                {"id": uuid.UUID(set_id)},
            )
            assert row["status"] == QUIZ_SET_RUNNING
            assert row["lease_token"] == 1

            other = await _set(
                db, sets, await _notebook(db, user), user, requested_count=2
            )
            stub = _StubGeneration(db)
            worker = QuizGenerationWorker(
                session_factory=db, sets=sets, generation=stub
            )
            await asyncio.gather(
                worker.process_quiz_set(other), worker.process_quiz_set(other)
            )
            assert len(stub.calls) == 2
            assert await _status(db, other) == QUIZ_SET_COMPLETED
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_pipeline_crash_is_logged(monkeypatch):
    """管线真崩了必须有 `quiz_set_generation_crashed`，且 _jobs 里不留幽灵。

    这是重构时的回归锁：`_track` 的 done 回调原来只做「摘引用 + 落异常」，摘
    引用的改动很容易把第二条顺手删掉，之后就只剩 asyncio 的
    "Task exception was never retrieved"。
    """
    from workers import quiz_generation_worker as worker_module
    from workers.quiz_generation_worker import QuizGenerationWorker

    from modules.quiz.set_service import QuizSetService

    user = unique_user("t_lease_crash")
    async with make_db() as db:
        try:
            sets = QuizSetService(session_factory=db)
            set_id = await _set(
                db, sets, await _notebook(db, user), user, requested_count=1
            )
            recorder = _RecordingLogger()
            monkeypatch.setattr(worker_module, "logger", recorder)

            worker = QuizGenerationWorker(session_factory=db, sets=sets)

            async def _boom(_set_id: str, _token: int) -> None:
                raise RuntimeError("管线炸了")

            monkeypatch.setattr(worker, "_run_pipeline", _boom)

            async def _process(sid: str) -> None:
                await worker.process_quiz_set(sid)

            monkeypatch.setattr(worker_module, "process_quiz_set", _process)

            worker.schedule(set_id)
            for _ in range(20):
                await asyncio.sleep(0.05)
                if "quiz_set_generation_crashed" in recorder.names():
                    break

            assert "quiz_set_generation_crashed" in recorder.names()
            crash = [e for e in recorder.events if e[1] == "quiz_set_generation_crashed"][0]
            assert crash[2]["set_id"] == set_id
            assert "管线炸了" in crash[2]["error"]
            assert worker._jobs == set()
            assert worker._leased == {}
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_fill_failures_resets_reclaims():
    """用户点「补全」要把回收计数归零，否则判死的卡永远回到第 0 轮。

    不归零的后果：`lease_reclaims=3` 的卡重跑又抖一次 → 回收时 `3+1 >= 3`
    立刻再判死，用户点多少次都在第 0 轮被回收。
    """
    from modules.quiz.set_service import QuizSetService

    user = unique_user("t_lease_fill")
    async with make_db() as db:
        try:
            sets = QuizSetService(session_factory=db)
            set_id = await _set(
                db, sets, await _notebook(db, user), user, requested_count=2
            )
            await execute(
                db,
                """
                UPDATE quiz_sets
                   SET status = 'interrupted', lease_reclaims = 3,
                       next_visible_at = now() + interval '1 hour',
                       error_message = '上次生成中断'
                 WHERE id = :id
                """,
                {"id": uuid.UUID(set_id)},
            )

            summary = await sets.fill_failures(set_id, user)
            assert summary["status"] == QUIZ_SET_INTERRUPTED

            row = await _fetch_one(
                db,
                "SELECT lease_reclaims, manual_next_visible_at, next_visible_at "
                "FROM quiz_sets WHERE id = :id",
                {"id": uuid.UUID(set_id)},
            )
            assert row["lease_reclaims"] == 0
            assert row["manual_next_visible_at"] is not None

            assert await _claim(sets, set_id) == 1
            assert await _status(db, set_id) == QUIZ_SET_RUNNING
        finally:
            await cleanup_user(db, user)




@requires_db
@pytest.mark.asyncio
async def test_old_holder_writes_are_rejected_after_interrupt():
    """旧持有者写不进任何计数/终态；新持有者写同一个字段成功。

    第二条断言是关键：只证明「抛了异常」不够，必须证明**库里没变**——否则条件写
    可能只是抛了异常但仍然写进去了。
    """
    from modules.quiz.set_service import LeaseLost, QuizSetService

    user = unique_user("t_lease_old")
    async with make_db() as db:
        try:
            sets = QuizSetService(session_factory=db)
            set_id = await _set(
                db, sets, await _notebook(db, user), user, requested_count=2
            )
            old_token = await _claim(sets, set_id)
            assert old_token == 1

            await execute(
                db,
                """
                UPDATE quiz_sets
                   SET status = 'interrupted',
                       lease_expires_at = now() - interval '1 second'
                 WHERE id = :id
                """,
                {"id": uuid.UUID(set_id)},
            )

            with pytest.raises(LeaseLost):
                await sets.update_fields(
                    set_id, lease_token=old_token, generated_count=99
                )
            row = await _fetch_one(
                db,
                "SELECT generated_count FROM quiz_sets WHERE id = :id",
                {"id": uuid.UUID(set_id)},
            )
            assert row["generated_count"] == 0, "条件写抛了异常却仍然写进去了"

            assert (
                await sets.finish(set_id, lease_token=old_token)
                is False
            )
            assert await _status(db, set_id) == QUIZ_SET_INTERRUPTED

            new_token = await _claim(sets, set_id)
            assert new_token == old_token + 1
            assert (
                await sets.update_fields(
                    set_id, lease_token=new_token, generated_count=99
                )
                == 1
            )
            row = await _fetch_one(
                db,
                "SELECT generated_count FROM quiz_sets WHERE id = :id",
                {"id": uuid.UUID(set_id)},
            )
            assert row["generated_count"] == 99
        finally:
            await cleanup_user(db, user)


class _SlowStub(_StubGeneration):

    def __init__(self, session_factory, delay: float) -> None:
        super().__init__(session_factory)
        self.delay = delay

    async def generate_quiz_with_verification(self, **kwargs) -> dict:
        await asyncio.sleep(self.delay)
        return await super().generate_quiz_with_verification(**kwargs)


@requires_db
@pytest.mark.asyncio
async def test_heartbeat_keeps_lease_alive_while_step_hangs():
    """单步跑 3 个租约时长，租约仍被续着（心跳与 LLM 调用解耦）。

    缩小版：lease=2s（心跳 0.5s），替身睡 6s，观察点在 4.5s——超过 2 个租约。
    改前红：把心跳循环停掉（不启动它）跑同一段，`lease_expires_at` 在 2 秒后就
    停在过去，收敛会把这张卡当成「没人续租」。
    """
    from workers.quiz_generation_worker import QuizGenerationWorker

    from modules.quiz.set_service import QuizSetService

    user = unique_user("t_lease_beat")
    async with make_db() as db:
        try:
            sets = QuizSetService(session_factory=db)
            set_id = await _set(
                db, sets, await _notebook(db, user), user, requested_count=1
            )
            worker = QuizGenerationWorker(
                session_factory=db,
                sets=sets,
                generation=_SlowStub(db, delay=6.0),
                poll_interval=0.2,
                lease_seconds=2,
            )

            worker_task = asyncio.create_task(worker.start())
            try:
                await asyncio.sleep(4.5)
                row = await _fetch_one(
                    db,
                    "SELECT status, lease_expires_at, lease_reclaims, "
                    "lease_expires_at > now() AS alive FROM quiz_sets WHERE id = :id",
                    {"id": uuid.UUID(set_id)},
                )
                assert row["status"] == QUIZ_SET_RUNNING
                assert row["alive"] is True, "租约没被心跳续上"
                assert row["lease_reclaims"] == 0, "这张卡被误判成超租约而回收了"
            finally:
                await worker.shutdown()
                worker_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await worker_task
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_heartbeat_loop_survives_a_db_error(monkeypatch):
    """心跳循环里一次 DB 抖动不能让循环退出：退出等于全部在途租约一起过期。"""
    from workers.quiz_generation_worker import QuizGenerationWorker

    from modules.quiz.set_service import QuizSetService

    user = unique_user("t_lease_beat_err")
    async with make_db() as db:
        try:
            sets = QuizSetService(session_factory=db)
            set_id = await _set(
                db, sets, await _notebook(db, user), user, requested_count=1
            )
            worker = QuizGenerationWorker(
                session_factory=db, sets=sets, lease_seconds=2
            )
            token = await _claim(sets, set_id, owner=worker._owner)
            worker._leased[set_id] = (token, None)

            real = sets.renew_leases
            calls: list[int] = []

            async def _flaky(**kwargs):
                calls.append(1)
                if len(calls) == 1:
                    raise RuntimeError("连接池抖了一下")
                return await real(**kwargs)

            monkeypatch.setattr(sets, "renew_leases", _flaky)

            worker.running = True
            loop_task = asyncio.create_task(worker._heartbeat_loop())
            try:
                await asyncio.sleep(1.8)
            finally:
                worker.running = False
                loop_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await loop_task

            assert len(calls) >= 2, "第一次失败后循环退出了"
            row = await _fetch_one(
                db,
                "SELECT lease_expires_at > now() AS alive FROM quiz_sets WHERE id = :id",
                {"id": uuid.UUID(set_id)},
            )
            assert row["alive"] is True
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_shutdown_expires_own_leases():
    """关停把本进程的租约置到过去：下一个进程的第一轮收敛立刻能接手。

    不写终态（status 仍 running、owner 不变）：管线可能还活着，收尾归 R4。
    """
    from workers.quiz_generation_worker import QuizGenerationWorker

    from modules.quiz.set_service import QuizSetService

    user = unique_user("t_lease_shutdown")
    async with make_db() as db:
        try:
            sets = QuizSetService(session_factory=db)
            set_id = await _set(
                db, sets, await _notebook(db, user), user, requested_count=1
            )
            worker = QuizGenerationWorker(
                session_factory=db, sets=sets, lease_seconds=60
            )
            await _claim(sets, set_id, owner=worker._owner)

            await worker.shutdown()

            row = await _fetch_one(
                db,
                "SELECT status, owner, lease_expires_at < now() AS expired "
                "FROM quiz_sets WHERE id = :id",
                {"id": uuid.UUID(set_id)},
            )
            assert row["status"] == QUIZ_SET_RUNNING
            assert row["owner"] == worker._owner
            assert row["expired"] is True

            assert await worker.reconcile_once() == 1
            assert await _status(db, set_id) == QUIZ_SET_PENDING
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_cap_starved_warns_after_three_rounds(monkeypatch):
    """cap 顶满连续 3 轮才记一条 `quiz_worker_cap_starved`（处置信号，不是状态）。

    它要回答的是「这台 worker 是不是被一张卡堵了 90 秒」：单张卡时顶满一次是正常
    的，连续三轮顶满才说明那张卡卡住了——看到这条就该在「提 cap」与「加单题
    deadline」之间做决定（两者都不在 R2 的范围里）。
    """
    from workers import quiz_generation_worker as worker_module
    from workers.quiz_generation_worker import QuizGenerationWorker

    from modules.quiz.set_service import QuizSetService

    user = unique_user("t_lease_cap")
    async with make_db() as db:
        try:
            sets = QuizSetService(session_factory=db)
            set_id = await _set(
                db, sets, await _notebook(db, user), user, requested_count=2
            )
            recorder = _RecordingLogger()
            monkeypatch.setattr(worker_module, "logger", recorder)

            worker = QuizGenerationWorker(
                session_factory=db, sets=sets, lease_seconds=60, max_concurrency=1
            )
            await _claim(sets, set_id, owner=worker._owner)
            worker._leased[set_id] = (1, None)

            for _ in range(2):
                await worker.reconcile_once()
            assert "quiz_worker_cap_starved" not in recorder.names()

            await worker.reconcile_once()
            assert "quiz_worker_cap_starved" in recorder.names()
            starved = [
                e for e in recorder.events if e[1] == "quiz_worker_cap_starved"
            ][-1]
            assert starved[2]["cap"] == 1
            assert starved[2]["running"] == 1

            await worker.reconcile_once()
            assert (
                len([e for e in recorder.events if e[1] == "quiz_worker_cap_starved"])
                == 1
            )
        finally:
            await cleanup_user(db, user)




async def _park(db, set_id: str, *, status: str, lease: str, reclaims: int = 0) -> None:
    await execute(
        db,
        f"""
        UPDATE quiz_sets
           SET status = :status, owner = 'dead:1:deadbeef', lease_token = 1,
               lease_expires_at = {lease}, lease_reclaims = :reclaims
         WHERE id = :id
        """,
        {"id": uuid.UUID(set_id), "status": status, "reclaims": reclaims},
    )


@requires_db
@pytest.mark.asyncio
async def test_reconcile_reclaims_expired_lease():
    """kill -9 之后的那张卡：一轮收敛就离开 running，回到可派发的 pending。

    进程内版本（真实进程的版本见报告里的 kill -9 实验）。断言的是外观可观测量：
    status / owner / 回收计数 / 退避窗口，不是「某个方法被调了几次」。
    """
    from workers.quiz_generation_worker import QuizGenerationWorker

    from modules.quiz.set_service import QuizSetService

    user = unique_user("t_lease_reclaim")
    async with make_db() as db:
        try:
            sets = QuizSetService(session_factory=db)
            set_id = await _set(
                db, sets, await _notebook(db, user), user, requested_count=5
            )
            await _park(db, set_id, status=QUIZ_SET_RUNNING,
                        lease="now() - interval '1 second'")
            worker = QuizGenerationWorker(
                session_factory=db, sets=sets, lease_seconds=60
            )

            await worker.reconcile_once()

            row = await _fetch_one(
                db,
                "SELECT status, owner, lease_reclaims, next_visible_at > now() AS backed_off "
                "FROM quiz_sets WHERE id = :id",
                {"id": uuid.UUID(set_id)},
            )
            assert row["status"] == QUIZ_SET_PENDING
            assert row["owner"] is None
            assert row["lease_reclaims"] == 1
            assert row["backed_off"] is True
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_reclaim_limit_marks_interrupted():
    """回收次数到顶 → 判死（带用户看得懂的原因），不再自动重跑。"""
    from workers.quiz_generation_worker import QuizGenerationWorker

    from modules.quiz.set_service import QuizSetService

    user = unique_user("t_lease_limit")
    async with make_db() as db:
        try:
            sets = QuizSetService(session_factory=db)
            set_id = await _set(
                db, sets, await _notebook(db, user), user, requested_count=2
            )
            await _park(db, set_id, status=QUIZ_SET_RUNNING,
                        lease="now() - interval '1 second'", reclaims=2)
            worker = QuizGenerationWorker(
                session_factory=db, sets=sets, lease_seconds=60
            )

            await worker.reconcile_once()

            row = await _fetch_one(
                db,
                "SELECT status, error_message, completed_at, lease_reclaims "
                "FROM quiz_sets WHERE id = :id",
                {"id": uuid.UUID(set_id)},
            )
            assert row["status"] == QUIZ_SET_INTERRUPTED
            assert row["error_message"] == "上次生成中断"
            assert row["completed_at"] is not None
            assert row["lease_reclaims"] == 3

            assert (
                await sets.claim(
                    set_id,
                    owner="test:1:aaaaaaaa",
                    lease_seconds=60,
                    auto_retry_limit=1,
                    claimable=QUIZ_SET_DISPATCHABLE,
                )
                is None
            )
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_reconcile_finishes_satisfied_card():
    """题已经出齐、只是死在写终态之前 → 收尾成 completed，不是打回 pending。

    同一轮里没被回收成 pending 就是顺序的证据（收尾必须在回收之前）。
    """
    from workers.quiz_generation_worker import QuizGenerationWorker

    from modules.quiz.set_service import QuizSetService

    user = unique_user("t_lease_finish")
    async with make_db() as db:
        try:
            sets = QuizSetService(session_factory=db)
            set_id = await _set(
                db, sets, await _notebook(db, user), user, requested_count=3
            )
            for index in range(3):
                await execute(
                    db,
                    """
                    INSERT INTO quizzes (id, set_id, slot, question, correct_answer, difficulty, quiz_type)
                    VALUES (:id, :set_id, :slot, :q, '答案', 'medium', 'fill_blank')
                    """,
                    {
                        "id": uuid.uuid4(),
                        "set_id": uuid.UUID(set_id),
                        "slot": index,
                        "q": f"第 {index + 1} 题",
                    },
                )
            await _park(db, set_id, status=QUIZ_SET_RUNNING,
                        lease="now() - interval '1 second'")
            worker = QuizGenerationWorker(
                session_factory=db, sets=sets, lease_seconds=60
            )

            await worker.reconcile_once()

            row = await _fetch_one(
                db,
                "SELECT status, generated_count, owner, lease_expires_at, "
                "lease_reclaims FROM quiz_sets WHERE id = :id",
                {"id": uuid.UUID(set_id)},
            )
            assert row["status"] == QUIZ_SET_COMPLETED
            assert row["generated_count"] == 3
            assert row["owner"] is None
            assert row["lease_expires_at"] is None
            assert row["lease_reclaims"] == 0
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_reconcile_finishes_null_lease_card():
    """`lease_expires_at` 为 NULL 的老行也进收尾候选（NULL 当「无限久以前」）。

    这一条钉住 A3：原来收尾写成裸 `lease_expires_at < now()`，NULL 行永远进不了
    候选——既不会收尾也不会回收，一个字节都不动，就是永久卡死。
    """
    from workers.quiz_generation_worker import QuizGenerationWorker

    from modules.quiz.set_service import QuizSetService

    user = unique_user("t_lease_null")
    async with make_db() as db:
        try:
            sets = QuizSetService(session_factory=db)
            set_id = await _set(
                db, sets, await _notebook(db, user), user, requested_count=1
            )
            await execute(
                db,
                """
                INSERT INTO quizzes (id, set_id, slot, question, correct_answer, difficulty, quiz_type)
                VALUES (:id, :set_id, 0, '唯一的一题', '答案', 'medium', 'fill_blank')
                """,
                {"id": uuid.uuid4(), "set_id": uuid.UUID(set_id)},
            )
            await execute(
                db,
                "UPDATE quiz_sets SET status = 'running', owner = 'old:3:00000000', "
                "lease_token = 1, lease_expires_at = NULL WHERE id = :id",
                {"id": uuid.UUID(set_id)},
            )
            worker = QuizGenerationWorker(
                session_factory=db, sets=sets, lease_seconds=60
            )

            await worker.reconcile_once()

            assert await _status(db, set_id) == QUIZ_SET_COMPLETED
        finally:
            await cleanup_user(db, user)


