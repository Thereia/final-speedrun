
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone
from typing import Protocol

import structlog

from modules.preference.reviewer import PreferenceReviewer
from modules.preference.store import PreferenceCursor, PreferenceStore
from storage.database import get_session

logger = structlog.get_logger()

MIN_USER_MESSAGES = 6

WINDOW_CHAR_BUDGET = 8000


def _key(created_at: datetime, message_id) -> tuple[datetime, str]:
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    else:
        created_at = created_at.astimezone(timezone.utc)
    return (created_at, str(message_id))


def _budgeted_window(messages: list[dict]) -> list[dict]:
    window: list[dict] = []
    used = 0
    for message in messages:
        cost = len(message.get("content") or "")
        if window and used + cost > WINDOW_CHAR_BUDGET:
            break
        window.append(message)
        used += cost
    return window


class MessageWindowSource(Protocol):
    async def notebook_messages(self, *, notebook_id, user_id) -> list[dict]: ...


_registered_source: "MessageWindowSource | None" = None


def register_message_source(source: "MessageWindowSource") -> None:
    global _registered_source
    _registered_source = source


class _RepositorySource:
    def __init__(self, repository, session_factory) -> None:
        self._repository = repository
        self._session = session_factory

    async def notebook_messages(self, *, notebook_id, user_id) -> list[dict]:
        async with self._session() as session:
            return await self._repository.notebook_messages_for_owner(
                session, notebook_id=uuid.UUID(str(notebook_id)), user_id=user_id
            )


class ReviewWindowReader:

    def __init__(
        self,
        session_factory=get_session,
        *,
        repository=None,
        source: "MessageWindowSource | None" = None,
    ) -> None:
        self._source = source
        if repository is not None:
            self._source = _RepositorySource(repository, session_factory)

    @property
    def source(self) -> "MessageWindowSource":
        resolved = self._source or _registered_source
        if resolved is None:
            raise RuntimeError(
                "没有注册消息来源：装配处应调用 register_message_source(...)"
            )
        return resolved

    async def messages_after(
        self, user_id: str, notebook_id: str, cursor: PreferenceCursor | None
    ) -> list[dict]:
        rows = await self.source.notebook_messages(
            notebook_id=notebook_id, user_id=user_id
        )

        messages = [
            {
                "id": str(row["id"]),
                "role": row["role"],
                "content": row["content"],
                "created_at": row["created_at"],
            }
            for row in rows
        ]
        if cursor is None:
            return messages

        bound = _key(cursor.created_at, cursor.message_id)
        return [
            message
            for message in messages
            if _key(message["created_at"], message["id"]) > bound
        ]


class ReviewScheduler:

    def __init__(
        self,
        store: PreferenceStore | None = None,
        reviewer: PreferenceReviewer | None = None,
        reader: ReviewWindowReader | None = None,
    ) -> None:
        self._store = store or PreferenceStore()
        self._reviewer = reviewer or PreferenceReviewer()
        self._reader = reader or ReviewWindowReader()
        self._locks: dict[str, asyncio.Lock] = {}
        self._tasks: set[asyncio.Task] = set()


    def on_turn_completed(
        self, user_id: str, notebook_id: str
    ) -> asyncio.Task | None:
        return self._spawn(user_id, notebook_id)

    def maybe_review_on_open(
        self, user_id: str, notebook_id: str
    ) -> asyncio.Task | None:
        return self._spawn(user_id, notebook_id)

    def _spawn(self, user_id: str, notebook_id: str) -> asyncio.Task | None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            logger.warning(
                "prefs_review_no_loop", user_id=user_id, notebook_id=str(notebook_id)
            )
            return None

        lock = self._locks.setdefault(str(notebook_id), asyncio.Lock())
        task = loop.create_task(self._review_when_due(user_id, notebook_id, lock))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _review_when_due(
        self, user_id: str, notebook_id: str, lock: asyncio.Lock
    ) -> None:
        try:
            async with lock:
                await self._review_if_due(user_id, notebook_id)
        except Exception as exc:
            logger.warning(
                "prefs_review_failed",
                error=str(exc),
                user_id=user_id,
                notebook_id=str(notebook_id),
            )


    async def _review_if_due(self, user_id: str, notebook_id: str) -> None:
        cursor = await self._store.cursor(user_id, notebook_id)
        messages = await self._reader.messages_after(user_id, notebook_id, cursor)

        user_messages = sum(1 for m in messages if m.get("role") == "user")
        if user_messages < MIN_USER_MESSAGES:
            return

        window = _budgeted_window(messages)
        if not window:
            return

        current = await self._store.load(user_id)
        reviewed = await asyncio.to_thread(
            self._reviewer.review,
            current,
            window,
            session_id=f"prefs-review:{notebook_id}",
        )
        if reviewed is None:
            return

        last = window[-1]
        committed = await self._store.commit(
            user_id,
            notebook_id,
            reviewed,
            last["id"],
            last["created_at"],
        )
        logger.info(
            "prefs_review_finished",
            user_id=user_id,
            notebook_id=str(notebook_id),
            fed=len(window),
            committed=committed,
        )


preference_scheduler = ReviewScheduler()
