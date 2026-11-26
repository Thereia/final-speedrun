"""出题 worker：三态收尾、补缺额、自动重试、启动扫描（真实 PostgreSQL）。

LLM 全在进程内替掉（`_StubGeneration`），一条网络请求都不发。替身真写
`quizzes` 行，所以「缺额补全」与「已成功的题不重出」是在真表上验的。

钉住的行为：

1. 一部分题失败 → `partial`，失败的题数如实记账，成功的题留在库里；
2. 一道都没成 → `failed`，并且立刻自动重试一次（最多一次，计数封顶后就停）；
3. 补全只补 `requested - generated`，已成功的题行一个字段都不变；
4. 终态套卡不再被抢（重复排期是无操作）；
5. 启动扫描只把「超租约的 running」判成 interrupted，没超租约的不动。
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from datetime import datetime, timedelta, timezone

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
from domain import (
    QUIZ_SET_COMPLETED,
    QUIZ_SET_DISPATCHABLE as DISPATCHABLE,
    QUIZ_SET_FAILED,
    QUIZ_SET_INTERRUPTED,
    QUIZ_SET_PARTIAL,
    QUIZ_SET_PENDING,
    QUIZ_SET_RUNNING,
)
from services.notebook_service import NotebookService
from services.quiz_set_service import QuizSetService
from workers.quiz_generation_worker import QuizGenerationWorker

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not db_available(), reason="需要真实 PostgreSQL（状态机与计数要看真约束）"
    ),
]


class _StubGeneration:
    """替身出题服务：按剧本成功/失败，成功时真的往 quizzes 写一行。

    调用顺序即剧本顺序：`fail_calls` 里的序号（从 1 起）抛异常，模拟
    「LLM 返回不是有效 JSON」这类单题失败。
    """

    def __init__(self, session_factory, fail_calls: set[int] | None = None) -> None:
        self._session = session_factory
        self.fail_calls = fail_calls or set()
        self.calls: list[dict] = []

    async def generate_quiz_with_verification(
        self,
        set_id: str,
        difficulty: str,
        session_id: str | None = None,
        slot: int | None = None,
        **_: object,
    ) -> dict:
        self.calls.append(
            {
                "set_id": set_id,
                "difficulty": difficulty,
                "session_id": session_id,
                "slot": slot,
            }
        )
        if len(self.calls) in self.fail_calls:
            raise RuntimeError("LLM 返回不是有效 JSON（被截断）")

        quiz_id = uuid.uuid4()
        async with self._session() as session:
            from sqlalchemy import text

            # 必须真的写 slot：R3 的缺额是「空位的补集」，不写位置等于空位一个都没
            # 少，「只补缺额」的用例会多调好几次替身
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
                    "q": f"第 {len(self.calls)} 次生成出来的题",
                    "d": difficulty,
                },
            )
            await session.commit()

        return {
            "id": str(quiz_id),
            "set_id": set_id,
            "slot": slot,
            "question": f"第 {len(self.calls)} 次生成出来的题",
            "correct_answer": "答案",
            "difficulty": difficulty,
            "options": None,
        }


async def _notebook(db, user: str) -> str:
    return (
        await NotebookService(session_factory=db).create(
            user_id=user, title="出题 worker"
        )
    )["notebook_id"]


async def _set(db, sets: QuizSetService, notebook_id: str, user: str, **kwargs) -> str:
    created = await sets.create(
        notebook_id=notebook_id,
        user_id=user,
        requested_count=kwargs.pop("requested_count", 1),
        difficulty=kwargs.pop("difficulty", "medium"),
        **kwargs,
    )
    return created["id"]


async def _status(db, set_id: str) -> str:
    return await fetch_scalar(
        db, "SELECT status FROM quiz_sets WHERE id = :id", {"id": uuid.UUID(set_id)}
    )


async def _quiz_count(db, set_id: str) -> int:
    return await fetch_scalar(
        db, "SELECT COUNT(*) FROM quizzes WHERE set_id = :id", {"id": uuid.UUID(set_id)}
    )


async def _claim_token(sets: QuizSetService, set_id: str) -> int:
    """认领一次拿回令牌：收尾/计数写都必须带它（§6.4）。"""
    claim = await sets.claim(
        set_id, owner="test:1:aaaaaaaa", lease_seconds=60, auto_retry_limit=1
    )
    assert claim is not None, "这张卡本该可认领"
    return claim["lease_token"]


# --------------------------------------------------------------------------
# 三态收尾
# --------------------------------------------------------------------------


@requires_db
@pytest.mark.asyncio
async def test_worker_ends_partial_when_some_quizzes_fail():
    """2 成 1 败 → partial：成功的题留在库里，失败数如实记账。"""
    user = unique_user("t_qw_partial")
    async with make_db() as db:
        try:
            sets = QuizSetService(session_factory=db)
            set_id = await _set(
                db, sets, await _notebook(db, user), user, requested_count=3
            )
            stub = _StubGeneration(db, fail_calls={2})
            worker = QuizGenerationWorker(session_factory=db, sets=sets, generation=stub)

            await worker.process_quiz_set(set_id)

            assert await _status(db, set_id) == QUIZ_SET_PARTIAL
            row = (
                await fetch_all(
                    db,
                    "SELECT generated_count, failed_count, error_message, "
                    "auto_retries_used, started_at, heartbeat_at "
                    "FROM quiz_sets WHERE id = :id",
                    {"id": uuid.UUID(set_id)},
                )
            )[0]
            assert (row["generated_count"], row["failed_count"]) == (2, 1)
            assert "道题生成失败" in row["error_message"]
            # partial 不自动重试：用户决定要不要补
            assert row["auto_retries_used"] == 0
            assert await _quiz_count(db, set_id) == 2
            assert row["started_at"] is not None
            assert row["heartbeat_at"] is not None
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_worker_ends_failed_and_auto_retries_exactly_once():
    """全败 → failed，立刻自动重试一次；额度用完后轮询器不再起跑它。"""
    user = unique_user("t_qw_failed")
    async with make_db() as db:
        try:
            sets = QuizSetService(session_factory=db)
            set_id = await _set(
                db, sets, await _notebook(db, user), user, requested_count=1
            )
            stub = _StubGeneration(db, fail_calls={1, 2, 3})
            worker = QuizGenerationWorker(session_factory=db, sets=sets, generation=stub)

            await worker.process_quiz_set(set_id)

            assert await _status(db, set_id) == QUIZ_SET_FAILED
            # 首跑 1 次 + 自动重试 1 次 = 2 次调用
            assert len(stub.calls) == 2
            row = (
                await fetch_all(
                    db,
                    "SELECT generated_count, failed_count, auto_retries_used "
                    "FROM quiz_sets WHERE id = :id",
                    {"id": uuid.UUID(set_id)},
                )
            )[0]
            assert row["generated_count"] == 0
            # 认领把 failed_count 归零（R3）：两轮各失败 1 次，只反映最近一次跑
            assert row["failed_count"] == 1
            assert row["auto_retries_used"] == 1
            assert await _quiz_count(db, set_id) == 0

            # 额度封顶：自动派发不再起跑它（剩下只能等用户点重试）。
            # 判据落在认领那条 SQL 的 WHERE 里：同一张卡用自动派发的可认领集合拿
            # 不到，用用户路径的全集才拿得到。
            assert (
                await sets.claim(
                    set_id,
                    owner="test:1:aaaaaaaa",
                    lease_seconds=60,
                    auto_retry_limit=1,
                    claimable=DISPATCHABLE,
                )
                is None
            )
            assert await _status(db, set_id) == QUIZ_SET_FAILED
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_worker_only_fills_the_deficit():
    """补全只补缺额：已成功的题不重出，题行内容不变。"""
    user = unique_user("t_qw_fill")
    async with make_db() as db:
        try:
            sets = QuizSetService(session_factory=db)
            notebook_id = await _notebook(db, user)
            set_id = await _set(db, sets, notebook_id, user, requested_count=3)
            token = await _claim_token(sets, set_id)

            # 先造一道「已经成功」的题，并把套卡落成 1/3 的 partial
            kept_id = uuid.uuid4()
            from sqlalchemy import text

            async with db() as session:
                await session.execute(
                    text(
                        """
                        INSERT INTO quizzes (id, set_id, slot, question, correct_answer, difficulty)
                        VALUES (:id, :set_id, 0, '已经出好的题', '答案', 'medium')
                        """
                    ),
                    {"id": kept_id, "set_id": uuid.UUID(set_id)},
                )
                await session.commit()
            await sets.finish(set_id, error_message="第 2/3 道题生成失败", lease_token=token)
            assert await _status(db, set_id) == QUIZ_SET_PARTIAL

            stub = _StubGeneration(db)
            worker = QuizGenerationWorker(session_factory=db, sets=sets, generation=stub)
            await worker.process_quiz_set(set_id)

            # 只补 2 道，不是 3 道
            assert len(stub.calls) == 2
            assert await _status(db, set_id) == QUIZ_SET_COMPLETED
            rows = await fetch_all(
                db,
                "SELECT id, question FROM quizzes WHERE set_id = :id ORDER BY question",
                {"id": uuid.UUID(set_id)},
            )
            assert await _quiz_count(db, set_id) == 3
            assert str(kept_id) in {str(r["id"]) for r in rows}
            assert "已经出好的题" in {r["question"] for r in rows}
            assert (
                await fetch_scalar(
                    db,
                    "SELECT generated_count FROM quiz_sets WHERE id = :id",
                    {"id": uuid.UUID(set_id)},
                )
                == 3
            )
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_terminal_set_is_not_claimed():
    """completed 的套卡不会被抢：重复排期是无操作，不多烧一次 LLM。"""
    user = unique_user("t_qw_done")
    async with make_db() as db:
        try:
            sets = QuizSetService(session_factory=db)
            set_id = await _set(
                db, sets, await _notebook(db, user), user, requested_count=1
            )
            token = await _claim_token(sets, set_id)
            # 终态按产物行数判（R3）：先真写一道题，收尾才会是 completed
            from sqlalchemy import text

            async with db() as session:
                await session.execute(
                    text(
                        """
                        INSERT INTO quizzes (id, set_id, slot, question, correct_answer, difficulty)
                        VALUES (:id, :set_id, 0, '唯一的一题', '答案', 'medium')
                        """
                    ),
                    {"id": uuid.uuid4(), "set_id": uuid.UUID(set_id)},
                )
                await session.commit()
            await sets.finish(set_id, lease_token=token)

            stub = _StubGeneration(db)
            worker = QuizGenerationWorker(session_factory=db, sets=sets, generation=stub)
            await worker.process_quiz_set(set_id)

            assert stub.calls == []
            assert await _status(db, set_id) == QUIZ_SET_COMPLETED
        finally:
            await cleanup_user(db, user)


# --------------------------------------------------------------------------
# 常驻轮询器
# --------------------------------------------------------------------------


@requires_db
@pytest.mark.asyncio
async def test_resident_poller_claims_pending_sets():
    """常驻轮询器真的会捡起 pending 套卡（不是只有直调 process_quiz_set 才动）。

    这条用例存在的理由：`poll_pending_sets` 曾经调 `claimable_ids()` 少传一个参数，
    每条用例直调 process_quiz_set 都过，只有真的把 start() 跑起来才暴露——
    worker 会每轮打一条 poll_error 然后什么都不做。
    """
    user = unique_user("t_qw_poll_run")
    async with make_db() as db:
        try:
            sets = QuizSetService(session_factory=db)
            set_id = await _set(
                db, sets, await _notebook(db, user), user, requested_count=2
            )
            stub = _StubGeneration(db)
            worker = QuizGenerationWorker(
                session_factory=db, sets=sets, generation=stub, poll_interval=0.05
            )

            task = asyncio.create_task(worker.start())
            try:
                for _ in range(100):
                    await asyncio.sleep(0.05)
                    if await _status(db, set_id) == QUIZ_SET_COMPLETED:
                        break
            finally:
                worker.stop()
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task

            assert await _status(db, set_id) == QUIZ_SET_COMPLETED
            assert await _quiz_count(db, set_id) == 2
            assert len(stub.calls) == 2
        finally:
            await cleanup_user(db, user)


# --------------------------------------------------------------------------
# 收敛
# --------------------------------------------------------------------------


@requires_db
@pytest.mark.asyncio
async def test_reconcile_only_touches_expired_leases():
    """收敛只动「租约过期」的 running；租约没过期的一个字节都不碰。

    R2 之前这条用例按 `heartbeat_at` 判（10 分钟没心跳就判 interrupted）。R2 之后
    判据只有 `lease_expires_at`，heartbeat_at 不参与任何 WHERE——两个钟各判一次
    正是要消灭的形状。第一次回收是 `running → pending`（带退避），不是判死。
    """
    user = unique_user("t_qw_scan")
    async with make_db() as db:
        try:
            sets = QuizSetService(session_factory=db)
            notebook_id = await _notebook(db, user)

            expired_id = await _set(db, sets, notebook_id, user, requested_count=2)
            alive_id = await _set(db, sets, notebook_id, user, requested_count=2)
            null_id = await _set(db, sets, notebook_id, user, requested_count=2)

            from sqlalchemy import text

            async with db() as session:
                # 租约已过期：没人续租了
                await session.execute(
                    text(
                        "UPDATE quiz_sets SET status = 'running', owner = 'dead:1:deadbeef', "
                        "lease_token = 1, lease_expires_at = now() - interval '1 second' "
                        "WHERE id = :id"
                    ),
                    {"id": uuid.UUID(expired_id)},
                )
                # 租约还有效：另一个进程正在跑，动它就是抢别人的活
                await session.execute(
                    text(
                        "UPDATE quiz_sets SET status = 'running', owner = 'live:2:cafe0000', "
                        "lease_token = 1, lease_expires_at = now() + interval '1 minute' "
                        "WHERE id = :id"
                    ),
                    {"id": uuid.UUID(alive_id)},
                )
                # 升级前在跑的老行：lease_expires_at 是 NULL，一律当「无限久以前」
                await session.execute(
                    text(
                        "UPDATE quiz_sets SET status = 'running', owner = 'old:3:00000000', "
                        "lease_token = 1, lease_expires_at = NULL WHERE id = :id"
                    ),
                    {"id": uuid.UUID(null_id)},
                )
                await session.commit()

            worker = QuizGenerationWorker(
                session_factory=db,
                sets=sets,
                generation=_StubGeneration(db),
                lease_seconds=60,
            )
            changed = await worker.reconcile_once()

            assert changed == 2
            assert await _status(db, expired_id) == QUIZ_SET_PENDING
            assert await _status(db, null_id) == QUIZ_SET_PENDING
            assert await _status(db, alive_id) == QUIZ_SET_RUNNING
            assert await fetch_scalar(
                db,
                "SELECT count(*) FROM quiz_sets WHERE id = :id AND lease_expires_at > now()",
                {"id": uuid.UUID(alive_id)},
            ) == 1
        finally:
            await cleanup_user(db, user)

@requires_db
@pytest.mark.asyncio
async def test_poll_scope_covers_pending_and_retryable_failed_only():
    """派发范围：待跑的 + 失败但自动重试没用完的；partial / 判死的不自动起跑。

    R2 之前这条用例数 `claimable_ids()` 的返回值；那个方法已经删掉（判据搬进了
    认领 SQL 的 WHERE），所以改成直接问「这张卡能不能被认领」：
    - `claim_next()`（收敛派发）只挑 pending 与可自动重试的 failed；
    - `claim()`（接口排期，用户点「补全」）认全部可认领前态。
    两条一起钉住，才说明「窄派发 + 宽用户路径」不是把用户的出路也堵了。
    """
    user = unique_user("t_qw_poll")
    async with make_db() as db:
        try:
            sets = QuizSetService(session_factory=db)
            notebook_id = await _notebook(db, user)

            pending_id = await _set(db, sets, notebook_id, user, requested_count=1)

            retryable_id = await _set(db, sets, notebook_id, user, requested_count=1)
            retryable_token = await _claim_token(sets, retryable_id)
            await sets.finish(retryable_id, lease_token=retryable_token)

            exhausted_id = await _set(db, sets, notebook_id, user, requested_count=1)
            exhausted_token = await _claim_token(sets, exhausted_id)
            await sets.update_fields(exhausted_id, auto_retries_used=1)
            await sets.finish(exhausted_id, lease_token=exhausted_token)

            partial_id = await _set(db, sets, notebook_id, user, requested_count=2)
            partial_token = await _claim_token(sets, partial_id)
            # partial 需要一道真的产物行：终态按行数判（R3）
            from sqlalchemy import text

            async with db() as session:
                await session.execute(
                    text(
                        """
                        INSERT INTO quizzes (id, set_id, slot, question, correct_answer, difficulty)
                        VALUES (:id, :set_id, 0, '半套里的唯一一题', '答案', 'medium')
                        """
                    ),
                    {"id": uuid.uuid4(), "set_id": uuid.UUID(partial_id)},
                )
                await session.commit()
            await sets.finish(partial_id, lease_token=partial_token)

            owner = "test:1:aaaaaaaa"

            async def _dispatchable(set_id: str) -> bool:
                return (
                    await sets.claim(
                        set_id,
                        owner=owner,
                        lease_seconds=60,
                        auto_retry_limit=1,
                        claimable=DISPATCHABLE,
                    )
                    is not None
                )

            assert await _dispatchable(pending_id)
            assert await _dispatchable(retryable_id)
            assert not await _dispatchable(exhausted_id)
            assert not await _dispatchable(partial_id)

            # 用户的出路没被堵：partial 走用户路径（全量可认领前态）能拿到
            assert (
                await sets.claim(
                    partial_id, owner=owner, lease_seconds=60, auto_retry_limit=1
                )
                is not None
            )
            assert await _status(db, partial_id) == QUIZ_SET_RUNNING
        finally:
            await cleanup_user(db, user)
