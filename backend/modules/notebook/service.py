
from __future__ import annotations

import uuid
from datetime import datetime
from pathlib import Path

import structlog

from domain import uuid_text
from exceptions import NotFoundException, ValidationError
from modules.files.store import FILE_STORE_DIR, delete_orphaned_file, remove_file_artifacts
from time_text import to_iso
from storage.database import get_session
from modules.notebook.repository import NotebookRepository

logger = structlog.get_logger()

TITLE_MAX_LENGTH = 200


class NotebookService:

    def __init__(
        self,
        session_factory=get_session,
        file_store_dir=None,
        repository: NotebookRepository | None = None,
    ) -> None:
        self._session = session_factory
        self.repository = repository or NotebookRepository()
        self.file_store_dir = (
            Path(file_store_dir) if file_store_dir is not None else FILE_STORE_DIR
        )


    async def touch_last_message_at(self, session, notebook_id, now) -> None:
        await self.repository.touch_last_message_at(
            session, notebook_id=notebook_id, now=now
        )

    async def touch(self, session, notebook_id, now) -> None:
        await self.repository.touch(session, notebook_id, now)

    @staticmethod
    def _normalize_title(title: str | None) -> str:
        normalized = (title or "").strip()
        if not normalized:
            raise ValidationError("笔记本标题不能为空")
        if len(normalized) > TITLE_MAX_LENGTH:
            raise ValidationError(f"笔记本标题过长（最多 {TITLE_MAX_LENGTH} 字）")
        return normalized

    @staticmethod
    def _parse_uuid(value: str, message: str = "笔记本不存在") -> uuid.UUID:
        try:
            return uuid.UUID(str(value))
        except (TypeError, ValueError):
            raise NotFoundException(message) from None

    @staticmethod
    def _iso(value) -> str | None:
        return to_iso(value)

    @staticmethod
    def _summary(row) -> dict:
        """一行 notebooks（带 file_count / message_count）→ 对外摘要。

        两个计数由 SQL 的相关子查询给出，所以这里只做字段搬运与布尔化。
        """
        return {
            "notebook_id": uuid_text(row["id"]),
            "title": row["title"],
            "created_at": NotebookService._iso(row["created_at"]),
            "updated_at": NotebookService._iso(row["updated_at"]),
            "last_message_at": NotebookService._iso(row["last_message_at"]),
            "file_count": row["file_count"],
            "message_count": row["message_count"],
            "is_pinned": bool(row["is_pinned"]),
            "is_archived": row["archived_at"] is not None,
        }


    async def require_notebook(self, notebook_id: str, user_id: str) -> dict:
        nid = self._parse_uuid(notebook_id)
        async with self._session() as session:
            row = await self.repository.get(session, nid, user_id)

        if row is None:
            raise NotFoundException("笔记本不存在")
        return {
            "notebook_id": uuid_text(row["id"]),
            "user_id": row["user_id"],
            "title": row["title"],
            "created_at": self._iso(row["created_at"]),
            "updated_at": self._iso(row["updated_at"]),
            "last_message_at": self._iso(row["last_message_at"]),
            "is_pinned": bool(row["is_pinned"]),
            "is_archived": row["archived_at"] is not None,
        }


    async def create(self, user_id: str, title: str) -> dict:
        title = self._normalize_title(title)
        notebook_id = uuid.uuid4()
        now = datetime.utcnow()

        async with self._session() as session:
            await self.repository.create(
                session,
                notebook_id=notebook_id,
                user_id=user_id,
                title=title,
                now=now,
            )

        logger.info(
            "notebook_created", notebook_id=str(notebook_id), user_id=user_id
        )
        return {
            "notebook_id": str(notebook_id),
            "title": title,
            "created_at": self._iso(now),
            "updated_at": self._iso(now),
            "last_message_at": None,
            "file_count": 0,
            "message_count": 0,
            "is_pinned": False,
            "is_archived": False,
        }

    async def list_for_user(self, user_id: str) -> list[dict]:
        async with self._session() as session:
            rows = await self.repository.list_for_user(session, user_id)

        return [self._summary(row) for row in rows]

    async def get(self, notebook_id: str, user_id: str) -> dict:
        notebook = await self.require_notebook(notebook_id, user_id)

        async with self._session() as session:
            counts = await self.repository.counts(
                session, uuid.UUID(notebook["notebook_id"])
            )
            rows = await self.repository.list_files(
                session, uuid.UUID(notebook["notebook_id"])
            )

        return {
            "notebook_id": notebook["notebook_id"],
            "title": notebook["title"],
            "created_at": notebook["created_at"],
            "updated_at": notebook["updated_at"],
            "last_message_at": notebook["last_message_at"],
            "file_count": counts["file_count"],
            "message_count": counts["message_count"],
            "is_pinned": notebook["is_pinned"],
            "is_archived": notebook["is_archived"],
            "files": [
                {
                    "file_id": uuid_text(row["file_id"]),
                    "title": row["title"],
                    "doc_type": row["doc_type"],
                    "category": row["category"],
                    "chunk_count": row["chunk_count"],
                    "is_enabled": row["is_enabled"],
                    "added_at": self._iso(row["added_at"]),
                    "exam_layout": row.get("exam_layout"),
                    "exam_question_count": int(row.get("exam_question_count") or 0),
                    "exam_page_count": int(row.get("exam_page_count") or 0),
                    "exam_classified_count": int(
                        row.get("exam_classified_count") or 0
                    ),
                    "exam_unclassified_count": int(
                        row.get("exam_unclassified_count") or 0
                    ),
                }
                for row in rows
            ],
        }

    async def update(
        self,
        notebook_id: str,
        user_id: str,
        *,
        title: str | None = None,
        is_pinned: bool | None = None,
        is_archived: bool | None = None,
    ) -> dict:
        notebook = await self.require_notebook(notebook_id, user_id)
        nid = uuid.UUID(notebook["notebook_id"])
        normalized_title = self._normalize_title(title) if title is not None else None
        now = datetime.utcnow()

        async with self._session() as session:
            row = await self.repository.update(
                session,
                notebook_id=nid,
                user_id=user_id,
                title=normalized_title,
                is_pinned=is_pinned,
                is_archived=is_archived,
                now=now,
            )

        if row is None:
            raise NotFoundException("笔记本不存在")

        logger.info(
            "notebook_updated",
            notebook_id=str(nid),
            title_changed=normalized_title is not None,
            is_pinned=is_pinned,
            is_archived=is_archived,
        )
        return self._summary(row)

    async def delete(self, notebook_id: str, user_id: str) -> None:
        notebook = await self.require_notebook(notebook_id, user_id)
        nid = uuid.UUID(notebook["notebook_id"])
        orphan_paths: list[str] = []

        async with self._session() as session:
            file_ids = await self.repository.file_ids(session, nid)
            await self.repository.delete(session, nid)

            for file_id in file_ids:
                deleted, file_path = await delete_orphaned_file(
                    session, file_id=file_id, user_id=user_id
                )
                if deleted:
                    orphan_paths.append(file_path)

        for path in orphan_paths:
            remove_file_artifacts(path, self.file_store_dir)

        logger.info(
            "notebook_deleted",
            notebook_id=str(nid),
            user_id=user_id,
            files_removed=len(orphan_paths),
        )



notebook_service = NotebookService()
