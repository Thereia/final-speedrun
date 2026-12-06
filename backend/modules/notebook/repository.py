
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import text

from storage.queries import chunk_count_sql

LIST_ORDER = "n.is_pinned DESC, COALESCE(n.last_message_at, n.updated_at) DESC"


def summary_counts_sql(notebook_ref: str) -> str:
    return (
        f"(SELECT COUNT(*) FROM notebook_files nf "
        f"WHERE nf.notebook_id = {notebook_ref}) AS file_count, "
        f"(SELECT COUNT(*) FROM messages m "
        f"WHERE m.notebook_id = {notebook_ref}) AS message_count"
    )


TOUCH_NOTEBOOK_SQL = "UPDATE notebooks SET updated_at = :now WHERE id = :notebook_id"


class NotebookRepository:

    async def get(self, session, notebook_id: uuid.UUID, user_id: str) -> dict | None:
        row = (
            await session.execute(
                text(
                    "SELECT id, user_id, title, created_at, updated_at, "
                    "       is_pinned, archived_at, last_message_at "
                    "FROM notebooks WHERE id = :notebook_id AND user_id = :user_id"
                ),
                {"notebook_id": notebook_id, "user_id": user_id},
            )
        ).mappings().first()
        return dict(row) if row is not None else None

    async def list_for_user(self, session, user_id: str) -> list[dict]:
        rows = (
            await session.execute(
                text(
                    "SELECT n.id, n.title, n.created_at, n.updated_at, "
                    "       n.last_message_at, n.is_pinned, n.archived_at, "
                    f"       {summary_counts_sql('n.id')} "
                    "FROM notebooks n "
                    "WHERE n.user_id = :user_id "
                    f"ORDER BY {LIST_ORDER}"
                ),
                {"user_id": user_id},
            )
        ).mappings().all()
        return [dict(row) for row in rows]

    async def create(
        self,
        session,
        *,
        notebook_id: uuid.UUID,
        user_id: str,
        title: str,
        now: datetime,
    ) -> None:
        await session.execute(
            text(
                "INSERT INTO notebooks "
                "(id, user_id, title, created_at, updated_at, is_pinned) "
                "VALUES (:id, :user_id, :title, :now, :now, false)"
            ),
            {"id": notebook_id, "user_id": user_id, "title": title, "now": now},
        )

    async def counts(self, session, notebook_id: uuid.UUID) -> dict:
        row = (
            await session.execute(
                text(f"SELECT {summary_counts_sql(':notebook_id')}"),
                {"notebook_id": notebook_id},
            )
        ).mappings().one()
        return dict(row)

    async def list_files(self, session, notebook_id: uuid.UUID) -> list[dict]:
        rows = (
            await session.execute(
                text(
                    "SELECT nf.file_id, "
                    "       COALESCE(nf.display_name, f.original_filename) AS title, "
                    "       f.doc_type, f.category, "
                    f"       {chunk_count_sql('nf.file_id')}, "
                    "       nf.added_at, nf.is_enabled, "
                    "       f.exam_layout, "
                    "       (SELECT count(*) FROM exam_questions q "
                    "         WHERE q.file_id = nf.file_id) AS exam_question_count, "
                    "       (SELECT count(DISTINCT c.page_number) FROM chunks c "
                    "         WHERE c.file_id = nf.file_id "
                    "           AND c.page_number IS NOT NULL) AS exam_page_count, "
                    "       COALESCE((SELECT c.classified_count "
                    "                   FROM exam_classifications c "
                    "                  WHERE c.file_id = nf.file_id "
                    "                    AND c.notebook_id = nf.notebook_id), 0) "
                    "           AS exam_classified_count, "
                    "       COALESCE((SELECT c.unclassified_count "
                    "                   FROM exam_classifications c "
                    "                  WHERE c.file_id = nf.file_id "
                    "                    AND c.notebook_id = nf.notebook_id), 0) "
                    "           AS exam_unclassified_count "
                    "FROM notebook_files nf "
                    "JOIN files f ON f.id = nf.file_id "
                    "WHERE nf.notebook_id = :notebook_id "
                    "ORDER BY nf.added_at"
                ),
                {"notebook_id": notebook_id},
            )
        ).mappings().all()
        return [dict(row) for row in rows]

    async def update(
        self,
        session,
        *,
        notebook_id: uuid.UUID,
        user_id: str,
        title: str | None,
        is_pinned: bool | None,
        is_archived: bool | None,
        now: datetime,
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    "UPDATE notebooks "
                    "SET title = COALESCE(CAST(:title AS varchar), title), "
                    "    updated_at = CASE WHEN CAST(:title AS varchar) IS NULL "
                    "        THEN updated_at "
                    "        ELSE :now END, "
                    "    is_pinned = COALESCE(CAST(:is_pinned AS boolean), is_pinned), "
                    "    archived_at = CASE CAST(:is_archived AS boolean) "
                    "        WHEN true THEN :now "
                    "        WHEN false THEN NULL "
                    "        ELSE archived_at "
                    "    END "
                    "WHERE id = :nid AND user_id = :user_id "
                    "RETURNING id, title, created_at, updated_at, "
                    "  last_message_at, is_pinned, archived_at, "
                    f"  {summary_counts_sql('notebooks.id')}"
                ),
                {
                    "title": title,
                    "is_pinned": is_pinned,
                    "is_archived": is_archived,
                    "now": now,
                    "nid": notebook_id,
                    "user_id": user_id,
                },
            )
        ).mappings().first()
        return dict(row) if row is not None else None

    async def touch_last_message_at(self, session, *, notebook_id, now) -> None:
        await session.execute(
            text("UPDATE notebooks SET last_message_at = :now WHERE id = :nid"),
            {"now": now, "nid": notebook_id},
        )

    async def touch(self, session, notebook_id: uuid.UUID, now: datetime) -> None:
        await session.execute(
            text(TOUCH_NOTEBOOK_SQL),
            {"now": now, "notebook_id": notebook_id},
        )

    async def file_ids(self, session, notebook_id: uuid.UUID) -> list[Any]:
        return list(
            (
                await session.execute(
                    text(
                        "SELECT DISTINCT file_id FROM notebook_files "
                        "WHERE notebook_id = :notebook_id"
                    ),
                    {"notebook_id": notebook_id},
                )
            ).scalars()
        )

    async def delete(self, session, notebook_id: uuid.UUID) -> None:
        await session.execute(
            text("DELETE FROM notebooks WHERE id = :notebook_id"),
            {"notebook_id": notebook_id},
        )
