
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

import structlog
from sqlalchemy.exc import IntegrityError

from infra.cache.keys import PREFS_KEY, PREFS_TTL
from storage.cache import Cache, RedisCache
from storage.database import get_session
from storage.preference_repository import PreferenceRepository

logger = structlog.get_logger()


@dataclass(frozen=True)
class PreferenceCursor:

    message_id: str
    created_at: datetime


def _aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class PreferenceStore:

    def __init__(
        self,
        session_factory=get_session,
        cache: Cache | None = None,
        *,
        repository: PreferenceRepository | None = None,
    ) -> None:
        self._session = session_factory
        self._cache = cache if cache is not None else RedisCache()
        self._repository = repository or PreferenceRepository()


    async def load(self, user_id: str) -> str:
        key = PREFS_KEY.format(user_id=user_id)
        try:
            cached = await self._cache.get(key)
        except Exception as exc:
            logger.warning(
                "prefs_cache_read_failed", error=str(exc), user_id=user_id
            )
        else:
            if cached is not None:
                return cached

        content = await self._load_from_db(user_id)
        await self._fill_cache(key, content, user_id)
        return content

    async def _load_from_db(self, user_id: str) -> str:
        async with self._session() as session:
            content = await self._repository.document_content(session, user_id)
        return content or ""

    async def _fill_cache(self, key: str, content: str, user_id: str) -> None:
        try:
            await self._cache.set(key, content, PREFS_TTL)
        except Exception as exc:
            logger.warning(
                "prefs_cache_write_failed", error=str(exc), user_id=user_id
            )

    async def cursor(self, user_id: str, notebook_id: str) -> PreferenceCursor | None:
        notebook = uuid.UUID(str(notebook_id))
        async with self._session() as session:
            row = await self._repository.review_cursor(
                session, user_id=user_id, notebook_id=notebook
            )

        if row is None:
            return None
        return PreferenceCursor(
            message_id=str(row["reviewed_through_message_id"]),
            created_at=row["reviewed_through_created_at"],
        )


    async def commit(
        self,
        user_id: str,
        notebook_id: str,
        content: str,
        through_message_id,
        through_created_at: datetime,
    ) -> bool:
        now = datetime.now(timezone.utc)
        message_id = uuid.UUID(str(through_message_id))
        reviewed_at = _aware_utc(through_created_at)
        notebook = uuid.UUID(str(notebook_id))

        try:
            async with self._session() as session:
                saved = await self._repository.write_document_and_cursor(
                    session,
                    user_id=user_id,
                    notebook_id=notebook,
                    content=content,
                    message_id=message_id,
                    reviewed_at=reviewed_at,
                    updated_at=now,
                )
        except IntegrityError as exc:
            logger.info(
                "prefs_commit_conflict",
                user_id=user_id,
                notebook_id=str(notebook_id),
                error=str(exc),
            )
            return False

        if not saved:
            return False

        await self._fill_cache(PREFS_KEY.format(user_id=user_id), content, user_id)
        logger.info(
            "prefs_committed",
            user_id=user_id,
            notebook_id=str(notebook_id),
            chars=len(content),
        )
        return True
