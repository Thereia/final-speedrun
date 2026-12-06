
from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import text

from domain import FILE_CATEGORY_EXAM
from storage import dialect
from storage.database import get_session
from storage.queries import chunk_count_sql


class SqlVectorStore:

    def __init__(self, session_factory=get_session):
        self._session = session_factory

    async def list_exam_files(
        self,
        notebook_id: str,
        user_id: str,
        file_ids: list[str] | None = None,
    ) -> list[dict]:
        sql = f"""
            SELECT f.id AS file_id,
                   COALESCE(nf.display_name, f.original_filename) AS title,
                   f.doc_type,
                   {chunk_count_sql("f.id", alias="segment_count")}
            FROM notebook_files nf
            JOIN notebooks n ON n.id = nf.notebook_id AND n.user_id = :user_id
            JOIN files f ON f.id = nf.file_id
            WHERE nf.notebook_id = :notebook_id
              AND nf.is_enabled
              AND f.user_id = :user_id
              AND f.category = :category
        """
        params: dict[str, Any] = {
            "notebook_id": dialect.uuid_param(notebook_id),
            "user_id": user_id,
            "category": FILE_CATEGORY_EXAM,
        }
        if file_ids is not None:
            sql += f" AND {dialect.any_list('f.id', ':file_ids', cast='uuid')}"
            params["file_ids"] = _id_list(file_ids)
        sql += " ORDER BY title"

        async with self._session() as session:
            rows = (
                await session.execute(text(sql), params)
            ).mappings().all()
        return [dict(row) for row in rows]

    async def read_document(
        self,
        notebook_id: str,
        user_id: str,
        name: str,
        page_start: int | None = None,
        page_end: int | None = None,
    ) -> str:
        sql = f"""
            SELECT c.chunk_index, c.page_number, c.content
            FROM chunks c
            JOIN files f ON f.id = c.file_id
            JOIN notebook_files nf ON nf.file_id = c.file_id
            JOIN notebooks n ON n.id = nf.notebook_id AND n.user_id = :user_id
            WHERE nf.notebook_id = :notebook_id
              AND nf.is_enabled
              AND f.user_id = :user_id
              AND f.category = :category
              AND (
                    {dialect.ilike("COALESCE(nf.display_name, f.original_filename)", ":name")}
                 OR {dialect.ilike("f.original_filename", ":name")}
              )
        """
        params: dict[str, Any] = {
            "notebook_id": dialect.uuid_param(notebook_id),
            "user_id": user_id,
            "category": FILE_CATEGORY_EXAM,
            "name": f"%{name}%",
        }
        if page_start is not None:
            sql += " AND c.page_number >= :page_start"
            params["page_start"] = page_start
        if page_end is not None:
            sql += " AND c.page_number <= :page_end"
            params["page_end"] = page_end
        sql += " ORDER BY c.chunk_index"

        async with self._session() as session:
            rows = (await session.execute(text(sql), params)).mappings().all()

        if not rows:
            return ""
        parts = []
        for row in rows:
            head = f"（第 {row['page_number']} 页）\n" if row["page_number"] else ""
            parts.append(head + row["content"])
        return "\n\n".join(parts)[:12000]


def _id_list(file_ids: list[str] | None):
    if file_ids is None:
        return None
    return dialect.any_param([uuid.UUID(str(file_id)) for file_id in file_ids])
