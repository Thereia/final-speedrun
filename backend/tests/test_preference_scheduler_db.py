
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from conftest import requires_db, unique_user
from modules.chat.repository import MessageRepository
from modules.preference.scheduler import ReviewScheduler, ReviewWindowReader
from modules.preference.store import PreferenceStore
from storage.cache import InMemoryCache


class _Reviewer:
    def __init__(self, result: str | None = "- 汇总偏好") -> None:
        self.result = result
        self.calls: list[dict] = []

    def review(self, current_markdown, window_messages, *, session_id=None):
        self.calls.append({"current": current_markdown, "window": list(window_messages)})
        return self.result


async def _make_user(db, username: str) -> None:
    async with db() as session:
        await session.execute(
            text(
                "INSERT INTO users (id, username, hashed_password, is_active, created_at) "
                "VALUES (:id, :u, 'x', true, :now)"
            ),
            {"id": uuid.uuid4(), "u": username, "now": datetime.utcnow()},
        )


async def _make_notebook(db, user_id: str, title: str = "偏好窗口") -> uuid.UUID:
    notebook_id = uuid.uuid4()
    now = datetime.utcnow()
    async with db() as session:
        await session.execute(
            text(
                "INSERT INTO notebooks (id, user_id, title, is_pinned, created_at, updated_at) "
                "VALUES (:id, :uid, :title, false, :now, :now)"
            ),
            {"id": notebook_id, "uid": user_id, "title": title, "now": now},
        )
    return notebook_id


async def _seed_messages(db, notebook_id, rows, start_minute: int = 0) -> list[dict]:
    seeded = []
    base = datetime(2026, 1, 1, 12, 0)
    async with db() as session:
        for index, (role, content) in enumerate(rows):
            message_id = uuid.uuid4()
            created_at = base + timedelta(minutes=(start_minute + index) * 2)
            await session.execute(
                text(
                    "INSERT INTO messages "
                    "(id, notebook_id, role, content, created_at) "
                    "VALUES (:id, :nid, :role, :content, :created_at)"
                ),
                {
                    "id": message_id,
                    "nid": notebook_id,
                    "role": role,
                    "content": content,
                    "created_at": created_at,
                },
            )
            seeded.append(
                {
                    "id": str(message_id),
                    "role": role,
                    "content": content,
                    "created_at": created_at,
                }
            )
    return seeded


async def _cleanup(db, user_id: str) -> None:
    async with db() as session:
        await session.execute(
            text("DELETE FROM notebooks WHERE user_id = :u"), {"u": user_id}
        )
        await session.execute(
            text("DELETE FROM users WHERE username = :u"), {"u": user_id}
        )


def _scheduler(db, reviewer: _Reviewer, cache) -> ReviewScheduler:
    return ReviewScheduler(
        store=PreferenceStore(session_factory=db, cache=cache),
        reviewer=reviewer,
        reader=ReviewWindowReader(repository=MessageRepository(), session_factory=db),
    )


def _pairs(count: int, content_len: int = 4) -> list[tuple[str, str]]:
    rows = []
    for index in range(count):
        rows.append(("user", f"第{index}问".ljust(content_len, "问")))
        rows.append(("assistant", f"第{index}答".ljust(content_len, "答")))
    return rows


@requires_db
@pytest.mark.asyncio
async def test_window_only_reads_own_notebook_and_cursor_advances_to_last_fed(db):
    user = unique_user("prefsched")
    await _make_user(db, user)
    notebook_id = await _make_notebook(db, user)
    other_notebook = await _make_notebook(db, user, "另一本")
    await _seed_messages(db, notebook_id, _pairs(6))
    await _seed_messages(db, other_notebook, _pairs(6))
    cache = InMemoryCache()
    reviewer = _Reviewer()
    scheduler = _scheduler(db, reviewer, cache)

    try:
        task = scheduler.on_turn_completed(user, str(notebook_id))
        assert task is not None
        await task

        assert len(reviewer.calls) == 1
        window = reviewer.calls[0]["window"]
        assert len(window) == 12
        assert [m["role"] for m in window] == ["user", "assistant"] * 6
        assert all("另一本" not in m["content"] for m in window)

        store = PreferenceStore(session_factory=db, cache=InMemoryCache())
        assert await store.load(user) == "- 汇总偏好"
        cursor = await store.cursor(user, str(notebook_id))
        assert cursor.message_id == window[-1]["id"]
        assert cursor.created_at == window[-1]["created_at"].replace(
            tzinfo=timezone.utc
        )

        await scheduler.on_turn_completed(user, str(notebook_id))
        assert len(reviewer.calls) == 1
    finally:
        await _cleanup(db, user)


@requires_db
@pytest.mark.asyncio
async def test_next_window_starts_after_cursor_and_needs_six_new_user_messages(db):
    user = unique_user("prefsched")
    await _make_user(db, user)
    notebook_id = await _make_notebook(db, user)
    seeded = await _seed_messages(db, notebook_id, _pairs(6))
    cache = InMemoryCache()
    reviewer = _Reviewer()
    scheduler = _scheduler(db, reviewer, cache)

    try:
        await scheduler.on_turn_completed(user, str(notebook_id))
        assert len(reviewer.calls) == 1

        await _seed_messages(
            db, notebook_id, [("user", f"补问{index}") for index in range(5)],
            start_minute=24,
        )
        await scheduler.on_turn_completed(user, str(notebook_id))
        assert len(reviewer.calls) == 1, "5 条新 user 消息不该触发复盘"

        new_rows = await _seed_messages(db, notebook_id, _pairs(1), start_minute=34)
        await scheduler.on_turn_completed(user, str(notebook_id))

        assert len(reviewer.calls) == 2
        second_window = reviewer.calls[1]["window"]
        second_ids = [m["id"] for m in second_window]
        assert not set(second_ids) & {m["id"] for m in seeded}, "窗口回退了"
        assert second_ids[-1] == new_rows[-1]["id"]

        store = PreferenceStore(session_factory=db, cache=InMemoryCache())
        cursor = await store.cursor(user, str(notebook_id))
        assert cursor.message_id == new_rows[-1]["id"]
    finally:
        await _cleanup(db, user)


@requires_db
@pytest.mark.asyncio
async def test_budget_advances_cursor_only_to_last_fed_message(db):
    user = unique_user("prefsched")
    await _make_user(db, user)
    notebook_id = await _make_notebook(db, user)
    rows = [
        (role, ("问" if role == "user" else "答") * 1000) for role, _ in _pairs(6)
    ]
    seeded = await _seed_messages(db, notebook_id, rows)
    reviewer = _Reviewer()
    scheduler = _scheduler(db, reviewer, InMemoryCache())

    try:
        await scheduler.on_turn_completed(user, str(notebook_id))

        assert len(reviewer.calls) == 1
        fed = reviewer.calls[0]["window"]
        assert len(fed) == 8
        assert sum(len(m["content"]) for m in fed) == 8000

        store = PreferenceStore(session_factory=db, cache=InMemoryCache())
        cursor = await store.cursor(user, str(notebook_id))
        assert cursor.message_id == fed[-1]["id"]
        assert cursor.message_id != seeded[-1]["id"], "游标推进过了头"
    finally:
        await _cleanup(db, user)
