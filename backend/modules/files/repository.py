
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Sequence

from sqlalchemy import text

from storage import dialect
from storage.queries import chunk_count_sql


class FileRepository:

    async def set_exam_layout(self, session, file_id, layout) -> None:
        await session.execute(
            text("UPDATE files SET exam_layout = :layout WHERE id = :file_id"),
            {"layout": layout, "file_id": file_id},
        )


    async def find_by_content(
        self, session, *, user_id: str, sha256: str, category: str
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    f"SELECT f.id, {chunk_count_sql('f.id')} "
                    "FROM files f "
                    "WHERE f.user_id = :user_id AND f.sha256 = :sha256 "
                    "AND f.category = :category"
                ),
                {"user_id": user_id, "sha256": sha256, "category": category},
            )
        ).mappings().first()
        if row is None:
            return None
        return {"file_id": row["id"], "chunk_count": row["chunk_count"]}

    async def notebook_file(
        self, session, *, notebook_id: uuid.UUID, file_id: uuid.UUID
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    "SELECT f.original_filename, f.file_path, f.doc_type "
                    "FROM files f "
                    "JOIN notebook_files nf ON nf.file_id = f.id "
                    "WHERE nf.notebook_id = :notebook_id AND f.id = :file_id"
                ),
                {
                    "notebook_id": dialect.uuid_param(notebook_id),
                    "file_id": dialect.uuid_param(file_id),
                },
            )
        ).mappings().first()
        return dict(row) if row is not None else None

    async def page_scan_state(
        self, session, *, notebook_id: uuid.UUID, file_id: uuid.UUID
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    "SELECT f.image_extraction_version "
                    "FROM files f "
                    "JOIN notebook_files nf ON nf.file_id = f.id "
                    "WHERE nf.notebook_id = :notebook_id AND f.id = :file_id"
                ),
                {
                    "notebook_id": dialect.uuid_param(notebook_id),
                    "file_id": dialect.uuid_param(file_id),
                },
            )
        ).mappings().first()
        return dict(row) if row is not None else None

    async def belongs_to_notebook(
        self, session, *, notebook_id: uuid.UUID, file_id: uuid.UUID
    ) -> bool:
        row = (
            await session.execute(
                text(
                    "SELECT 1 "
                    "FROM files f "
                    "JOIN notebook_files nf ON nf.file_id = f.id "
                    "WHERE nf.notebook_id = :notebook_id AND f.id = :file_id"
                ),
                {
                    "notebook_id": dialect.uuid_param(notebook_id),
                    "file_id": dialect.uuid_param(file_id),
                },
            )
        ).first()
        return row is not None

    async def image_counts_by_page(self, session, file_id: uuid.UUID) -> list[dict]:
        rows = (
            await session.execute(
                text(
                    "SELECT page_number, count(*) AS image_count "
                    "FROM page_images WHERE file_id = :file_id "
                    "GROUP BY page_number ORDER BY page_number"
                ),
                {"file_id": dialect.uuid_param(file_id)},
            )
        ).mappings().all()
        return [dict(row) for row in rows]

    async def reference_count(self, session, file_id: uuid.UUID) -> int:
        value = (
            await session.execute(
                text("SELECT COUNT(*) FROM notebook_files WHERE file_id = :file_id"),
                {"file_id": dialect.uuid_param(file_id)},
            )
        ).scalar_one()
        return int(value)

    async def all_file_ids(self, session) -> set:
        return set((await session.execute(text("SELECT id FROM files"))).scalars())

    async def quiz_source_file_ids(
        self,
        session,
        *,
        notebook_id: uuid.UUID,
        user_id: str,
        category: str,
        need_embedding: bool,
    ) -> list[str]:
        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT {dialect.cast("f.id", "text")} AS file_id
                    FROM notebook_files nf
                    JOIN files f ON f.id = nf.file_id
                    JOIN notebooks n ON n.id = nf.notebook_id AND n.user_id = :user_id
                    WHERE nf.notebook_id = :notebook_id
                      AND nf.is_enabled
                      AND f.user_id = :user_id
                      AND f.category = :category
                      AND (
                            {dialect.cast(":need_embedding", "bool")} = false
                         OR EXISTS (
                                SELECT 1 FROM chunks c
                                WHERE c.file_id = f.id AND c.embedding IS NOT NULL
                            )
                      )
                    ORDER BY COALESCE(nf.display_name, f.original_filename)
                    """
                ),
                {
                    "notebook_id": dialect.uuid_param(notebook_id),
                    "user_id": user_id,
                    "category": category,
                    "need_embedding": need_embedding,
                },
            )
        ).scalars().all()
        return [str(row) for row in rows]

    async def sampled_chunks(
        self,
        session,
        *,
        notebook_id: uuid.UUID,
        user_id: str,
        file_ids: Sequence[str],
        segments: int,
    ) -> list[dict]:
        segments_cast = dialect.cast(":segments", "int")
        by_page = dialect.cast(
            f"(s.page_number - s.min_page) * {segments_cast}", "numeric"
        )
        by_index = dialect.cast(f"(s.rn - 1) * {segments_cast}", "numeric")
        page_span = dialect.greatest("s.max_page - s.min_page + 1", "1")
        chunk_span = dialect.greatest("s.total", "1")
        pick = dialect.pick_one_per(
            "bucketed",
            "chunk_id, file_id, doc_title, page_number, chunk_index, content",
            "file_id, segment",
            "page_number NULLS LAST, chunk_index, chunk_id",
        )
        rows = (
            (
                await session.execute(
                    text(
                        f"""
                        WITH mine AS (
                            SELECT c.id AS chunk_id,
                                   c.file_id,
                                   c.chunk_index,
                                   c.page_number,
                                   c.content,
                                   COALESCE(nf.display_name, f.original_filename) AS doc_title
                            FROM chunks c
                            JOIN files f ON f.id = c.file_id
                            JOIN notebook_files nf ON nf.file_id = c.file_id
                                 AND nf.notebook_id = :notebook_id
                            JOIN notebooks n ON n.id = nf.notebook_id AND n.user_id = :user_id
                            WHERE nf.notebook_id = :notebook_id
                              AND nf.is_enabled
                              AND f.user_id = :user_id
                              AND c.embedding IS NOT NULL
                              AND {dialect.any_list("c.file_id", ":file_ids", cast="uuid")}
                        ),
                        spread AS (
                            SELECT m.*,
                                   MIN(m.page_number) OVER (PARTITION BY m.file_id) AS min_page,
                                   MAX(m.page_number) OVER (PARTITION BY m.file_id) AS max_page,
                                   ROW_NUMBER() OVER (
                                       PARTITION BY m.file_id
                                       ORDER BY m.page_number NULLS LAST, m.chunk_index
                                   ) AS rn,
                                   COUNT(*) OVER (PARTITION BY m.file_id) AS total
                            FROM mine m
                        ),
                        bucketed AS (
                            SELECT s.*,
                                   CASE
                                     WHEN s.page_number IS NOT NULL THEN
                                       floor(
                                           {by_page}
                                           / {page_span}
                                       )
                                     ELSE
                                       floor(
                                           {by_index}
                                           / {chunk_span}
                                       )
                                   END AS segment
                            FROM spread s
                        )
                        {pick}
                        """
                    ),
                    {
                        "notebook_id": dialect.uuid_param(notebook_id),
                        "user_id": user_id,
                        "file_ids": dialect.any_param(list(file_ids)),
                        "segments": int(segments),
                    },
                )
            )
            .mappings()
            .all()
        )
        return [dict(row) for row in rows]


    async def attach(
        self,
        session,
        *,
        notebook_id: uuid.UUID,
        file_id: uuid.UUID,
        display_name: str,
        now: datetime,
    ) -> None:
        await session.execute(
            text(
                "INSERT INTO notebook_files "
                "(id, notebook_id, file_id, display_name, added_at) "
                "VALUES (:id, :notebook_id, :file_id, :display_name, :now) "
                "ON CONFLICT (notebook_id, file_id) "
                "DO UPDATE SET display_name = EXCLUDED.display_name"
            ),
            {
                "id": dialect.uuid_param(uuid.uuid4()),
                "notebook_id": dialect.uuid_param(notebook_id),
                "file_id": dialect.uuid_param(file_id),
                "display_name": display_name,
                "now": now,
            },
        )

    async def set_enabled(
        self,
        session,
        *,
        notebook_id: uuid.UUID,
        file_id: uuid.UUID,
        enabled: bool,
    ) -> int:
        result = await session.execute(
            text(
                "UPDATE notebook_files SET is_enabled = :enabled "
                "WHERE notebook_id = :notebook_id AND file_id = :file_id"
            ),
            {
                "enabled": enabled,
                "notebook_id": dialect.uuid_param(notebook_id),
                "file_id": dialect.uuid_param(file_id),
            },
        )
        return result.rowcount

    async def detach(
        self, session, *, notebook_id: uuid.UUID, file_id: uuid.UUID
    ) -> int:
        result = await session.execute(
            text(
                "DELETE FROM notebook_files "
                "WHERE notebook_id = :notebook_id AND file_id = :file_id"
            ),
            {
                "notebook_id": dialect.uuid_param(notebook_id),
                "file_id": dialect.uuid_param(file_id),
            },
        )
        return result.rowcount

    async def delete_chunks(self, session, file_id: uuid.UUID) -> None:
        await session.execute(
            text("DELETE FROM chunks WHERE file_id = :file_id"),
            {"file_id": dialect.uuid_param(file_id)},
        )

    async def delete_page_images(self, session, file_id: uuid.UUID) -> None:
        await session.execute(
            text("DELETE FROM page_images WHERE file_id = :file_id"),
            {"file_id": dialect.uuid_param(file_id)},
        )

    async def delete_file(
        self, session, *, file_id: uuid.UUID, user_id: str
    ) -> tuple[bool, str | None]:
        row = (
            await session.execute(
                text(
                    "DELETE FROM files "
                    "WHERE id = :file_id AND user_id = :user_id "
                    "RETURNING file_path"
                ),
                {"file_id": dialect.uuid_param(file_id), "user_id": user_id},
            )
        ).first()
        if row is None:
            return False, None
        return True, row[0]
