
import asyncio
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from conftest import make_db, requires_db, unique_user
from infra.cache.keys import PREFS_KEY, PREFS_TTL
from config import get_settings
from modules.preference.store import PreferenceStore


class RecordingCache:

    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.expires: dict[str, int | None] = {}
        self.fail = False

    def _check(self) -> None:
        if self.fail:
            raise ConnectionError("redis down")

    async def get(self, key: str) -> str | None:
        self._check()
        return self.values.get(key)

    async def set(self, key: str, value: str, ttl: int | None = None) -> None:
        self._check()
        self.values[key] = value
        self.expires[key] = ttl

    async def delete(self, key: str) -> None:
        self._check()
        self.values.pop(key, None)
        self.expires.pop(key, None)


async def _make_user(db, username: str) -> None:
    async with db() as session:
        await session.execute(
            text(
                "INSERT INTO users (id, username, hashed_password, is_active, created_at) "
                "VALUES (:id, :username, 'x', true, :now)"
            ),
            {"id": uuid.uuid4(), "username": username, "now": datetime.utcnow()},
        )


async def _make_notebook(db, user_id: str) -> uuid.UUID:
    notebook_id = uuid.uuid4()
    now = datetime.utcnow()
    async with db() as session:
        await session.execute(
            text(
                "INSERT INTO notebooks "
                "(id, user_id, title, is_pinned, created_at, updated_at) "
                "VALUES (:id, :uid, '偏好测试', false, :now, :now)"
            ),
            {"id": notebook_id, "uid": user_id, "now": now},
        )
    return notebook_id


async def _cleanup(db, user_id: str) -> None:
    async with db() as session:
        await session.execute(
            text("DELETE FROM notebooks WHERE user_id = :uid"), {"uid": user_id}
        )
        await session.execute(
            text("DELETE FROM users WHERE username = :uid"), {"uid": user_id}
        )


async def _count(db, table: str, user_id: str) -> int:
    async with db() as session:
        return (
            await session.execute(
                text(f"SELECT COUNT(*) FROM {table} WHERE user_id = :uid"),
                {"uid": user_id},
            )
        ).scalar_one()


def _cursor_value():
    return uuid.uuid4(), datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)




@requires_db
@pytest.mark.asyncio
async def test_load_returns_empty_string_for_new_user(db):
    store = PreferenceStore(session_factory=db, cache=RecordingCache())

    assert await store.load("nobody_" + uuid.uuid4().hex[:8]) == ""




@requires_db
@pytest.mark.asyncio
async def test_commit_writes_doc_and_cursor_atomically(db):
    user = unique_user("pref")
    await _make_user(db, user)
    notebook_id = await _make_notebook(db, user)
    cache = RecordingCache()
    store = PreferenceStore(session_factory=db, cache=cache)
    message_id, created_at = _cursor_value()

    try:
        assert await store.commit(
            user, str(notebook_id), "- 先给结论", message_id, created_at
        )

        assert await store.load(user) == "- 先给结论"
        cursor = await store.cursor(user, str(notebook_id))
        assert cursor is not None
        assert cursor.message_id == str(message_id)
        assert cursor.created_at == created_at
        assert cache.values[PREFS_KEY.format(user_id=user)] == "- 先给结论"
        assert cache.expires[PREFS_KEY.format(user_id=user)] == PREFS_TTL
        assert await _count(db, "preference_docs", user) == 1
        assert await _count(db, "preference_review_state", user) == 1
    finally:
        await _cleanup(db, user)


@requires_db
@pytest.mark.asyncio
async def test_commit_updates_existing_doc_and_advances_cursor(db):
    user = unique_user("pref")
    await _make_user(db, user)
    notebook_id = await _make_notebook(db, user)
    store = PreferenceStore(session_factory=db, cache=RecordingCache())
    first_id = uuid.uuid4()
    second_id = uuid.uuid4()

    try:
        await store.commit(
            user, str(notebook_id), "- 第一条", first_id, datetime(2026, 1, 1, 12, 0)
        )
        await store.commit(
            user, str(notebook_id), "- 第一条\n- 第二条", second_id,
            datetime(2026, 1, 2, 12, 0),
        )

        assert await store.load(user) == "- 第一条\n- 第二条"
        cursor = await store.cursor(user, str(notebook_id))
        assert cursor.message_id == str(second_id)
        assert await _count(db, "preference_docs", user) == 1
        assert await _count(db, "preference_review_state", user) == 1
    finally:
        await _cleanup(db, user)




async def _wait_until_update_waits_for_lock(db) -> None:
    for _ in range(100):
        async with db() as session:
            waiting = (
                await session.execute(
                    text("SELECT COUNT(*) FROM pg_locks WHERE NOT granted")
                )
            ).scalar_one()
        if waiting:
            return
        await asyncio.sleep(0.05)
    raise AssertionError("commit 没有在等 preference_docs 的行锁，冲突路径没被触发")


@requires_db
@pytest.mark.asyncio
async def test_conflicting_commit_returns_false_without_moving_cursor(db):
    """另一个写入方在 commit 读到 version 之后、UPDATE 之前提交 → 返回 False。"""
    user = unique_user("pref")
    await _make_user(db, user)
    notebook_id = await _make_notebook(db, user)
    store = PreferenceStore(session_factory=db, cache=RecordingCache())
    seeded_id = uuid.uuid4()
    seeded_at = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    competing_id = uuid.uuid4()
    competing_at = datetime(2026, 1, 2, 12, 0, tzinfo=timezone.utc)

    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    try:
        assert await store.commit(user, str(notebook_id), "- 初始", seeded_id, seeded_at)

        conn = await engine.connect()
        await conn.begin()
        await conn.execute(
            text(
                "UPDATE preference_docs SET content = '- 竞争者', "
                "version = version + 1 WHERE user_id = :uid"
            ),
            {"uid": user},
        )

        task = asyncio.create_task(
            store.commit(user, str(notebook_id), "- 我的新版本", competing_id, competing_at)
        )
        try:
            await _wait_until_update_waits_for_lock(db)
            await conn.commit()
            assert await task is False
        finally:
            await conn.close()

        cursor = await store.cursor(user, str(notebook_id))
        assert cursor.message_id == str(seeded_id)
        assert cursor.created_at == seeded_at
        fresh = PreferenceStore(session_factory=db, cache=RecordingCache())
        assert await fresh.load(user) == "- 竞争者"
    finally:
        await engine.dispose()
        await _cleanup(db, user)


@requires_db
@pytest.mark.asyncio
async def test_retry_after_conflict_does_not_duplicate_rows(db):
    """失败重放：冲突后重试成功，doc / cursor 各一行，内容与游标都取新值。"""
    user = unique_user("pref")
    await _make_user(db, user)
    notebook_id = await _make_notebook(db, user)
    store = PreferenceStore(session_factory=db, cache=RecordingCache())
    seeded_id = uuid.uuid4()
    retried_id = uuid.uuid4()
    retried_at = datetime(2026, 3, 1, 8, 30, tzinfo=timezone.utc)

    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    try:
        await store.commit(
            user, str(notebook_id), "- 初始", seeded_id,
            datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc),
        )

        conn = await engine.connect()
        await conn.begin()
        await conn.execute(
            text(
                "UPDATE preference_docs SET version = version + 1 WHERE user_id = :uid"
            ),
            {"uid": user},
        )
        task = asyncio.create_task(
            store.commit(user, str(notebook_id), "- 冲突版本", uuid.uuid4(), retried_at)
        )
        await _wait_until_update_waits_for_lock(db)
        await conn.commit()
        await conn.close()
        assert await task is False

        assert await store.commit(user, str(notebook_id), "- 重放版本", retried_id, retried_at)

        assert await store.load(user) == "- 重放版本"
        cursor = await store.cursor(user, str(notebook_id))
        assert cursor.message_id == str(retried_id)
        assert await _count(db, "preference_docs", user) == 1
        assert await _count(db, "preference_review_state", user) == 1
    finally:
        await engine.dispose()
        await _cleanup(db, user)




@requires_db
@pytest.mark.asyncio
async def test_cache_miss_reads_db_and_refills_cache(db):
    user = unique_user("pref")
    await _make_user(db, user)
    notebook_id = await _make_notebook(db, user)
    cache = RecordingCache()
    store = PreferenceStore(session_factory=db, cache=cache)

    try:
        await store.commit(user, str(notebook_id), "- 缓存里的", uuid.uuid4(), datetime(2026, 5, 1))
        cache.values.clear()
        cache.expires.clear()
        async with db() as session:
            await session.execute(
                text("UPDATE preference_docs SET content = '- 库里的' WHERE user_id = :uid"),
                {"uid": user},
            )

        assert await store.load(user) == "- 库里的"
        assert cache.values[PREFS_KEY.format(user_id=user)] == "- 库里的"
        assert cache.expires[PREFS_KEY.format(user_id=user)] == PREFS_TTL
    finally:
        await _cleanup(db, user)


class _CountingSessions:

    def __init__(self, session_factory) -> None:
        self._factory = session_factory
        self.opens = 0

    @asynccontextmanager
    async def _open(self):
        self.opens += 1
        async with self._factory() as session:
            yield session

    def __call__(self):
        return self._open()


@requires_db
@pytest.mark.asyncio
async def test_cache_hit_skips_db(db):
    """命中缓存不该再开 session（即不查库）；把 load 改成每次查库这条会红。"""
    user = unique_user("pref")
    await _make_user(db, user)
    notebook_id = await _make_notebook(db, user)
    cache = RecordingCache()
    sessions = _CountingSessions(db)
    store = PreferenceStore(session_factory=sessions, cache=cache)

    try:
        await store.commit(
            user, str(notebook_id), "- 命中缓存", uuid.uuid4(), datetime(2026, 5, 1)
        )
        cache.values.clear()
        cache.expires.clear()
        assert await store.load(user) == "- 命中缓存"
        after_miss = sessions.opens
        assert after_miss == 2, f"commit + 一次回源的 session 数应为 2，实际 {after_miss}"

        assert await store.load(user) == "- 命中缓存"
        assert sessions.opens == after_miss, "命中缓存时又开了一次 session（查库了）"
    finally:
        await _cleanup(db, user)


@requires_db
@pytest.mark.asyncio
async def test_cache_failure_is_fail_open(db):
    """Redis 连不上时 load 照旧读库，不能把偏好变成 5xx 的源头。"""
    user = unique_user("pref")
    await _make_user(db, user)
    notebook_id = await _make_notebook(db, user)
    cache = RecordingCache()
    store = PreferenceStore(session_factory=db, cache=cache)

    try:
        await store.commit(user, str(notebook_id), "- 照常读", uuid.uuid4(), datetime(2026, 5, 1))
        cache.fail = True

        assert await store.load(user) == "- 照常读"
    finally:
        await _cleanup(db, user)




@requires_db
@pytest.mark.asyncio
async def test_deleting_user_cascades_both_preference_tables(db):
    user = unique_user("pref")
    await _make_user(db, user)
    notebook_id = await _make_notebook(db, user)
    store = PreferenceStore(session_factory=db, cache=RecordingCache())

    try:
        await store.commit(user, str(notebook_id), "- 会随账号消失", uuid.uuid4(), datetime(2026, 6, 1))
        assert await _count(db, "preference_docs", user) == 1
        assert await _count(db, "preference_review_state", user) == 1

        async with db() as session:
            await session.execute(
                text("DELETE FROM users WHERE username = :uid"), {"uid": user}
            )

        assert await _count(db, "preference_docs", user) == 0
        assert await _count(db, "preference_review_state", user) == 0
    finally:
        await _cleanup(db, user)




@requires_db
@pytest.mark.asyncio
async def test_migration_012_is_idempotent_and_drops_legacy_table(db):
    import importlib.util
    import sys
    from pathlib import Path

    backend_root = Path(__file__).resolve().parents[1]
    name = "migration_012_preference_docs"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name,
            backend_root / "migrations" / "012_preference_docs.py",
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    migration = sys.modules[name]

    async with db() as session:
        await session.execute(
            text("CREATE TABLE IF NOT EXISTS user_preferences (user_id varchar PRIMARY KEY)")
        )

    first = await migration.apply(session_factory=db)
    second = await migration.apply(session_factory=db)

    assert first.executed is True
    assert "user_preferences" in first.dropped
    assert second.executed is True
    assert second.dropped == [], "第二次不该再发现旧表"
    async with db() as session:
        for table in ("preference_docs", "preference_review_state"):
            exists = (
                await session.execute(
                    text("SELECT to_regclass(:name)"), {"name": table}
                )
            ).scalar()
            assert exists is not None, f"{table} 不存在"
        legacy = (
            await session.execute(text("SELECT to_regclass('user_preferences')"))
        ).scalar()
        assert legacy is None, "旧 user_preferences 表应在 012 中删除"
