"""R3：槽位 + 唯一约束 + 计数改推导 + 产物行条件写（真实 PostgreSQL）。

施工单 `docs/spec-r3-slot-idempotency.md` §8.1 的用例。其中 4 条是「改前红」：
它们今天就能写在 R2 的代码上并今天就失败，钉住的正是 R3 要杀的四个缺陷（原始
红色输出记在交付报告里）。

LLM 一条都不发：`_StubGeneration` 只写 `quizzes` 行。
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from sqlalchemy import event, text

from domain import (
    QUIZ_SET_COMPLETED,
    QUIZ_SET_FAILED,
    QUIZ_SET_PARTIAL,
)
from notebook_test_utils import (
    cleanup_user,
    db_available,
    fetch_all,
    fetch_scalar,
    make_db,
    requires_db,
    unique_user,
)
from services.notebook_service import NotebookService
from services.quiz_generation_service import QuizGenerationService
from services.quiz_set_service import LeaseLost, QuizSetService
from workers.quiz_generation_worker import QuizGenerationWorker

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not db_available(), reason="需要真实 PostgreSQL（唯一约束与计数要看真库）"
    ),
]


@pytest.fixture(scope="module", autouse=True)
def _slot_column_ready():
    """迁移 020 没跑过就整模块 skip 并说清怎么修。

    共享库（`conftest` 用 `get_settings().database_url`）上跑集成测试前必须先把 020
    应用过去：`create_all` 只补表不补列，缺列时每条用例都会 `UndefinedColumn`，
    那堆报错看不出根因。
    """
    if not db_available():
        pytest.skip("需要真实 PostgreSQL")

    async def _has_column() -> bool:
        from sqlalchemy.ext.asyncio import create_async_engine
        from sqlalchemy.pool import NullPool

        from config import get_settings

        engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
        try:
            async with engine.connect() as conn:
                found = await conn.scalar(
                    text(
                        "SELECT 1 FROM information_schema.columns "
                        "WHERE table_name = 'quizzes' AND column_name = 'slot'"
                    )
                )
                return found is not None
        finally:
            await engine.dispose()

    if not asyncio.run(_has_column()):
        pytest.skip("quizzes.slot 不存在：先跑 migrations/020_quiz_slot.py")


class _StubGeneration:
    """替身出题服务：成功时真的往 `quizzes` 写一行，并按剧本失败。

    `fail_calls` 里的序号（从 1 起）抛异常，模拟「LLM 返回不是有效 JSON」这类单题
    失败。`prepare_error` 非空时资料准备直接抛，用来触发管线的崩溃兜底路径。
    """

    def __init__(
        self,
        session_factory,
        fail_calls: set[int] | None = None,
        prepare_error: Exception | None = None,
    ) -> None:
        self._session = session_factory
        self.fail_calls = fail_calls or set()
        self.prepare_error = prepare_error
        self.calls: list[dict] = []
        self.prepare_calls = 0

    async def generate_quiz_with_verification(
        self, set_id: str, difficulty: str, slot: int, **_: object
    ) -> dict:
        self.calls.append({"set_id": set_id, "difficulty": difficulty, "slot": slot})
        if len(self.calls) in self.fail_calls:
            raise RuntimeError("LLM 返回不是有效 JSON（被截断）")

        quiz_id = uuid.uuid4()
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

    async def prepare_quiz_sources(self, **_: object) -> None:
        self.prepare_calls += 1
        if self.prepare_error is not None:
            raise self.prepare_error
        return None


async def _notebook(db, user: str) -> str:
    return (
        await NotebookService(session_factory=db).create(
            user_id=user, title="槽位"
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


async def _insert_quiz(
    db, set_id: str, question: str, slot: int | None = None
) -> uuid.UUID:
    """直接塞一道题；`slot=None` 只用于迁移回填那条用例（造出「没有位置的老行」）。"""
    quiz_id = uuid.uuid4()
    async with db() as session:
        await session.execute(
            text(
                """
                INSERT INTO quizzes (id, set_id, slot, question, correct_answer, difficulty)
                VALUES (:id, :set_id, :slot, :q, '答案', 'medium')
                """
            ),
            {
                "id": quiz_id,
                "set_id": uuid.UUID(set_id),
                "slot": slot,
                "q": question,
            },
        )
        await session.commit()
    return quiz_id


async def _status(db, set_id: str) -> str:
    return await fetch_scalar(
        db, "SELECT status FROM quiz_sets WHERE id = :id", {"id": uuid.UUID(set_id)}
    )


async def _quiz_count(db, set_id: str) -> int:
    return await fetch_scalar(
        db, "SELECT COUNT(*) FROM quizzes WHERE set_id = :id", {"id": uuid.UUID(set_id)}
    )


async def _slots(db, set_id: str) -> list[int]:
    rows = (
        await fetch_all(
            db,
            "SELECT slot FROM quizzes WHERE set_id = :id ORDER BY slot",
            {"id": uuid.UUID(set_id)},
        )
    )
    return [row["slot"] for row in rows]


async def _claim(sets: QuizSetService, set_id: str) -> int:
    claim = await sets.claim(
        set_id, owner="test:1:aaaaaaaa", lease_seconds=60, auto_retry_limit=1
    )
    assert claim is not None, "这张卡本该可认领"
    return claim["lease_token"]


async def _patch_counts(db, set_id: str, **fields) -> None:
    """直接改计数列：模拟「题已写、计数未写」的崩溃窗口。"""
    assignments = ", ".join(f"{key} = :{key}" for key in fields)
    async with db() as session:
        await session.execute(
            text(f"UPDATE quiz_sets SET {assignments} WHERE id = :id"),
            {**fields, "id": uuid.UUID(set_id)},
        )
        await session.commit()


# --------------------------------------------------------------------------
# §8.1 用例 1（改前红）：陈旧计数不加题
# --------------------------------------------------------------------------


@requires_db
@pytest.mark.asyncio
async def test_stale_generated_count_does_not_add_quizzes():
    """请求 2 道、库里已有 2 行、`generated_count` 却还是 1（崩溃窗口）。

    缺额必须由**空位**算，不能由那个陈旧的列算。改前 `missing = 2 - 1 = 1`，
    管线会多出一道题（3 行、超过 requested_count）。
    """
    user = unique_user("t_qs_stale")
    async with make_db() as db:
        try:
            sets = QuizSetService(session_factory=db)
            set_id = await _set(
                db, sets, await _notebook(db, user), user, requested_count=2
            )
            await _insert_quiz(db, set_id, "已经出好的第 1 题", slot=0)
            await _insert_quiz(db, set_id, "已经出好的第 2 题", slot=1)
            await _patch_counts(db, set_id, generated_count=1)

            stub = _StubGeneration(db)
            worker = QuizGenerationWorker(session_factory=db, sets=sets, generation=stub)
            await worker.process_quiz_set(set_id)

            assert stub.calls == [], "位置已经全满，替身一次都不该被调用"
            assert await _quiz_count(db, set_id) == 2
            assert await _status(db, set_id) == QUIZ_SET_COMPLETED
        finally:
            await cleanup_user(db, user)


# --------------------------------------------------------------------------
# §8.1 用例 5：位置是逻辑位置
# --------------------------------------------------------------------------


@requires_db
@pytest.mark.asyncio
async def test_positions_are_logical_not_insertion_order():
    """预置位置 0 与 2：唯一空位是 1，跑完三个位置都在、卡片 completed。

    它同时钉住「按 `COUNT` 顺延」那个错实现：那样会写位置 2 并撞
    `ux_quizzes_set_slot`，位置 1 永远空着，卡片只能落 partial。
    """
    user = unique_user("t_qs_gap")
    async with make_db() as db:
        try:
            sets = QuizSetService(session_factory=db)
            set_id = await _set(
                db, sets, await _notebook(db, user), user, requested_count=3
            )
            await _insert_quiz(db, set_id, "位置 0 的题", slot=0)
            await _insert_quiz(db, set_id, "位置 2 的题", slot=2)

            stub = _StubGeneration(db)
            worker = QuizGenerationWorker(session_factory=db, sets=sets, generation=stub)
            await worker.process_quiz_set(set_id)

            assert [call["slot"] for call in stub.calls] == [1]
            assert await _slots(db, set_id) == [0, 1, 2]
            assert await _quiz_count(db, set_id) == 3
            assert await _status(db, set_id) == QUIZ_SET_COMPLETED
        finally:
            await cleanup_user(db, user)


# --------------------------------------------------------------------------
# §8.1 用例 6：旧令牌写不进产物行
# --------------------------------------------------------------------------


@requires_db
@pytest.mark.asyncio
async def test_stale_token_cannot_write_a_quiz_row():
    """丢了租约的持有者插不进产物行：抛 `LeaseLost`，库里一个字节没变。

    断言「库里没变」而不只断言抛异常：吞掉异常的写法（返回 None 当「撞槽」）会
    让管线继续为别人出题。
    """
    user = unique_user("t_qs_token")
    async with make_db() as db:
        try:
            sets = QuizSetService(session_factory=db)
            set_id = await _set(
                db, sets, await _notebook(db, user), user, requested_count=2
            )
            old_token = await _claim(sets, set_id)
            # 模拟收敛判死：这两次都在同一毫秒里认领/判死
            async with db() as session:
                await session.execute(
                    text(
                        "UPDATE quiz_sets SET status = 'interrupted', "
                        "lease_expires_at = now() - interval '1 second' WHERE id = :id"
                    ),
                    {"id": uuid.UUID(set_id)},
                )
                await session.commit()
            # 新持有者接着认领：位置 0 归他
            new_token = await _claim(sets, set_id)
            assert new_token > old_token

            service = QuizGenerationService(session_factory=db)
            with pytest.raises(LeaseLost):
                await service._save_quiz(
                    set_id=uuid.UUID(set_id),
                    slot=0,
                    lease_token=old_token,
                    difficulty="medium",
                    question="旧持有者写的题",
                    correct_answer="答案",
                    options=None,
                )

            assert await _quiz_count(db, set_id) == 0
        finally:
            await cleanup_user(db, user)


# --------------------------------------------------------------------------
# §8.1 用例 7：撞槽返回 None
# --------------------------------------------------------------------------


@requires_db
@pytest.mark.asyncio
async def test_occupied_slot_returns_none_without_raising():
    """位置已经被占：返回 `None`（把这一位视为完成），不抛、不多一行。

    它是**预期结果**不是错误：抛出去会被 `_track` 的 done 回调记成「崩溃」，日志
    立刻失去信用（§5.5）。
    """
    user = unique_user("t_qs_conflict")
    async with make_db() as db:
        try:
            sets = QuizSetService(session_factory=db)
            set_id = await _set(
                db, sets, await _notebook(db, user), user, requested_count=2
            )
            token = await _claim(sets, set_id)
            await _insert_quiz(db, set_id, "先占住位置 1 的题", slot=1)

            service = QuizGenerationService(session_factory=db)
            written = await service._save_quiz(
                set_id=uuid.UUID(set_id),
                slot=1,
                lease_token=token,
                difficulty="medium",
                question="想挤进位置 1 的另一道题",
                correct_answer="答案",
                options=None,
            )

            assert written is None
            assert await _quiz_count(db, set_id) == 1
            assert await _slots(db, set_id) == [1]
        finally:
            await cleanup_user(db, user)


# --------------------------------------------------------------------------
# §8.1 用例 8：只补缺额
# --------------------------------------------------------------------------


@requires_db
@pytest.mark.asyncio
async def test_only_the_free_positions_are_filled():
    """请求 5 道、位置 0/2/4 已有：只补 1 与 3 两道，已成功的题一个字段都不变。"""
    user = unique_user("t_qs_fill")
    async with make_db() as db:
        try:
            sets = QuizSetService(session_factory=db)
            set_id = await _set(
                db, sets, await _notebook(db, user), user, requested_count=5
            )
            kept = {}
            for slot in (0, 2, 4):
                kept[slot] = await _insert_quiz(db, set_id, f"位置 {slot} 的题", slot=slot)

            stub = _StubGeneration(db)
            worker = QuizGenerationWorker(session_factory=db, sets=sets, generation=stub)
            await worker.process_quiz_set(set_id)

            assert [call["slot"] for call in stub.calls] == [1, 3]
            assert await _slots(db, set_id) == [0, 1, 2, 3, 4]
            assert await _status(db, set_id) == QUIZ_SET_COMPLETED
            rows = await fetch_all(
                db,
                "SELECT slot, id FROM quizzes WHERE set_id = :id",
                {"id": uuid.UUID(set_id)},
            )
            by_slot = {row["slot"]: row["id"] for row in rows}
            for slot, quiz_id in kept.items():
                assert by_slot[slot] == quiz_id, f"位置 {slot} 的题被换掉了"
        finally:
            await cleanup_user(db, user)


# --------------------------------------------------------------------------
# §8.1 用例 10：迁移幂等
# --------------------------------------------------------------------------


def _load_migration():
    """按文件路径加载迁移模块（migrations/ 不是包，不能直接 import）。"""
    backend_root = Path(__file__).resolve().parents[1]
    name = "migration_020_quiz_slot"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, backend_root / "migrations" / "020_quiz_slot.py"
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


@requires_db
@pytest.mark.asyncio
async def test_migration_is_idempotent_and_backfills_same_instant_rows():
    """`apply()` 连跑两次：第二次一行都不回填、列与索引都已在。

    两行 `created_at` 完全相同的「老行」必须拿到**两个不同的非 NULL 位置**——具体
    谁拿哪一个不要求（uuid 随机决定，§3.3），只要求不撞。
    """
    migration = _load_migration()

    user = unique_user("t_qs_migr")
    async with make_db() as db:
        try:
            sets = QuizSetService(session_factory=db)
            set_id = await _set(
                db, sets, await _notebook(db, user), user, requested_count=4
            )
            await _insert_quiz(db, set_id, "先有位置的行", slot=0)
            # 两行同刻 + 都没有位置：模拟「克隆套卡的 5 行 created_at 完全相同」
            async with db() as session:
                for question in ("同刻的行 A", "同刻的行 B"):
                    await session.execute(
                        text(
                            """
                            INSERT INTO quizzes
                                (id, set_id, slot, question, correct_answer,
                                 difficulty, created_at, updated_at)
                            VALUES
                                (:id, :set_id, NULL, :q, '答案', 'medium',
                                 '2026-11-25 23:15:00+00', '2026-11-25 23:15:00+00')
                            """
                        ),
                        {
                            "id": uuid.uuid4(),
                            "set_id": uuid.UUID(set_id),
                            "q": question,
                        },
                    )
                await session.commit()

            await migration.apply(db)
            slots = await _slots(db, set_id)
            assert len(slots) == 3
            assert all(slot is not None for slot in slots)
            assert len(set(slots)) == 3, f"回填给出了重复位置：{slots}"

            again = await migration.apply(db)
            assert again.backfilled == 0
            assert again.column_added is False
            assert again.index_created is False
            assert again.constraint_added is False
        finally:
            await cleanup_user(db, user)


# --------------------------------------------------------------------------
# §8.1 用例 2（改前红）：终态由行数定
# --------------------------------------------------------------------------


@requires_db
@pytest.mark.asyncio
async def test_finish_derives_status_from_row_count():
    """请求 3 道、库里已有 3 行：收尾必须落 `completed`。

    改前 `finish` 用**调用方传的**计数判三态，传 1 就落 `partial`（撒谎）。
    """
    user = unique_user("t_qs_finish")
    async with make_db() as db:
        try:
            sets = QuizSetService(session_factory=db)
            set_id = await _set(
                db, sets, await _notebook(db, user), user, requested_count=3
            )
            token = await _claim(sets, set_id)
            for slot in range(3):
                await _insert_quiz(db, set_id, f"已经出好的第 {slot + 1} 题", slot=slot)

            await sets.finish(set_id, lease_token=token)

            assert await _status(db, set_id) == QUIZ_SET_COMPLETED
            assert await fetch_scalar(
                db,
                "SELECT generated_count FROM quiz_sets WHERE id = :id",
                {"id": uuid.UUID(set_id)},
            ) == 3, "终态要把 generated_count 这个缓存刷成真值"
        finally:
            await cleanup_user(db, user)


# --------------------------------------------------------------------------
# §8.1 用例 3（改前红）：崩溃兜底也走推导
# --------------------------------------------------------------------------


@requires_db
@pytest.mark.asyncio
async def test_fail_quietly_derives_status_and_skips_auto_retry():
    """请求 3 道、已有 2 行，资料准备抛异常触发 `_fail_quietly`。

    有产物就落 `partial`（诚实），于是自动重试不触发（它只认 `failed`）。
    改前兜底写死 `failed`，自动重试会从头再跑一轮：空位只剩 1 个，白烧一轮。
    """
    user = unique_user("t_qs_quiet")
    async with make_db() as db:
        try:
            sets = QuizSetService(session_factory=db)
            set_id = await _set(
                db,
                sets,
                await _notebook(db, user),
                user,
                requested_count=3,
                file_ids=[str(uuid.uuid4())],
            )
            await _insert_quiz(db, set_id, "已经出好的第 1 题", slot=0)
            await _insert_quiz(db, set_id, "已经出好的第 2 题", slot=1)

            stub = _StubGeneration(db, prepare_error=RuntimeError("抽样失败"))
            worker = QuizGenerationWorker(session_factory=db, sets=sets, generation=stub)
            await worker.process_quiz_set(set_id)

            assert await _status(db, set_id) == QUIZ_SET_PARTIAL
            assert stub.prepare_calls == 1, "partial 不进自动重试，管线只该跑一轮"
        finally:
            await cleanup_user(db, user)


# --------------------------------------------------------------------------
# §8.1 用例 4（改前红）：failed_count 不跨认领累积
# --------------------------------------------------------------------------


@requires_db
@pytest.mark.asyncio
async def test_failed_count_resets_on_claim():
    """`failed_count` 只数「这一次跑失败了几道」，认领时归零。

    改前它跨认领累积：一张 5 道的卡重试两轮各失败 2 次会显示「4 道失败」。
    缺额不塞进这个数（那是 `已生成 x/y` 与 `error_message` 的事）。
    """
    user = unique_user("t_qs_reset")
    async with make_db() as db:
        try:
            sets = QuizSetService(session_factory=db)
            set_id = await _set(
                db, sets, await _notebook(db, user), user, requested_count=1
            )
            token = await _claim(sets, set_id)
            await sets.finish(set_id, lease_token=token)
            assert await _status(db, set_id) == QUIZ_SET_FAILED
            await _patch_counts(db, set_id, failed_count=4)

            claim = await sets.claim(
                set_id, owner="test:2:bbbbbbbb", lease_seconds=60, auto_retry_limit=1
            )
            assert claim is not None

            assert await fetch_scalar(
                db,
                "SELECT failed_count FROM quiz_sets WHERE id = :id",
                {"id": uuid.UUID(set_id)},
            ) == 0
        finally:
            await cleanup_user(db, user)


# --------------------------------------------------------------------------
# §8.1 用例 9：列表不 N+1
# --------------------------------------------------------------------------


@asynccontextmanager
async def _counted_db():
    """带 SQL 计数的 session 工厂：只数 SELECT，用来钉「不逐套 count(*)」。"""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    from config import get_settings

    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    statements: list[str] = []

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def _record(conn, cursor, statement, parameters, context, executemany):  # noqa: ARG001
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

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
        yield session_factory, statements
    finally:
        await engine.dispose()


@requires_db
@pytest.mark.asyncio
async def test_list_query_count_does_not_grow_with_set_count():
    """同一笔记本里 1 套与 5 套，`list_for_notebook` 的查询条数必须相等。

    今天各 2 条（笔记本 + 套卡）；R3 之后各 3 条（多一条 `GROUP BY` 拿题数）。
    断言相等而不是断具体数字：防的是「每套一次 count(*)」的 N+1。
    """
    user = unique_user("t_qs_nplus")
    async with _counted_db() as (db, statements):
        try:
            sets = QuizSetService(session_factory=db)
            notebook_one = await _notebook(db, user)
            await _set(db, sets, notebook_one, user, requested_count=1)

            notebook_five = await _notebook(db, user)
            for _ in range(5):
                await _set(db, sets, notebook_five, user, requested_count=1)

            statements.clear()
            one = await sets.list_for_notebook(notebook_one, user)
            count_one = len(statements)

            statements.clear()
            five = await sets.list_for_notebook(notebook_five, user)
            count_five = len(statements)

            assert len(one) == 1
            assert len(five) == 5
            assert count_one == count_five, (
                f"查询条数随套卡数增长：1 套 {count_one} 条，5 套 {count_five} 条"
            )
            assert count_one == 3
        finally:
            await cleanup_user(db, user)


# --------------------------------------------------------------------------
# §8.1 用例 11：不变量成立
# --------------------------------------------------------------------------


@requires_db
@pytest.mark.asyncio
async def test_invariant_holds_after_a_full_run():
    """跑完一轮管线（含一个缺口位）之后，§8.2 的不变量 SQL 必须返回 0 行。"""
    user = unique_user("t_qs_inv")
    async with make_db() as db:
        try:
            sets = QuizSetService(session_factory=db)
            notebook_id = await _notebook(db, user)
            set_id = await _set(
                db, sets, notebook_id, user, requested_count=3
            )
            await _insert_quiz(db, set_id, "位置 0 的题", slot=0)

            stub = _StubGeneration(db)
            worker = QuizGenerationWorker(session_factory=db, sets=sets, generation=stub)
            await worker.process_quiz_set(set_id)

            assert await _status(db, set_id) == QUIZ_SET_COMPLETED
            assert await _violations(db, user) == []
        finally:
            await cleanup_user(db, user)


# --------------------------------------------------------------------------
# §8.2：不变量 SQL
# --------------------------------------------------------------------------


INVARIANT_SQL = """
SELECT s.id, s.title, s.requested_count,
       count(q.id)                 AS rows_total,
       count(q.slot)               AS slotted,
       count(DISTINCT q.slot)      AS distinct_slots,
       COALESCE(max(q.slot), -1)   AS max_slot
  FROM quiz_sets s
  LEFT JOIN quizzes q ON q.set_id = s.id
 WHERE s.user_id = :user_id
 GROUP BY s.id, s.title, s.requested_count
HAVING count(q.id) <> count(q.slot)
    OR count(q.id) > s.requested_count
    OR count(DISTINCT q.slot) <> count(q.slot)
    OR COALESCE(max(q.slot), -1) >= s.requested_count
"""


async def _violations(db, user: str) -> list[dict]:
    """§8.2 的不变量：期望 0 行。四条 HAVING 各对应一个改前会坏的地方。"""
    return list(await fetch_all(db, INVARIANT_SQL, {"user_id": user}))
