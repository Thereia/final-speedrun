
from __future__ import annotations

import structlog

from storage.database import get_session
from storage.user_repository import UserRepository

logger = structlog.get_logger()


class AccountService:

    def __init__(self, session_factory=get_session) -> None:
        self._session = session_factory
        self._users = UserRepository()

    async def delete_account(self, *, username: str) -> list[str]:
        async with self._session() as session:
            file_paths = await self._users.delete_account(session, username)

        logger.info(
            "account_deleted", username=username, files_removed=len(file_paths)
        )
        return file_paths


account_service = AccountService()
