
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Sequence

from sqlalchemy import text

from storage import dialect
from storage.queries import ADVISORY_LOCK_SQL


CONTRIBUTIONS_SQL = """
    SELECT point_id, point, point_key, chunk_id, chunk_index,
           heading_path, page_number, section_idx, shared
      FROM (
        SELECT p.id            AS point_id,
               p.name          AS point,
               p.point_key     AS point_key,
               c.id            AS chunk_id,
               c.chunk_index   AS chunk_index,
               c.heading_path  AS heading_path,
               c.page_number   AS page_number,
               c.section_idx   AS section_idx,
               EXISTS (
                   SELECT 1
                     FROM knowledge_point_evidence other_e
                     JOIN chunks other_c ON other_c.id = other_e.chunk_id
                    WHERE other_e.point_id = p.id
                      AND other_c.file_id <> :file_id
               )               AS shared,
               ROW_NUMBER() OVER (
                   PARTITION BY p.id ORDER BY c.chunk_index, c.id
               )               AS rn
          FROM notebook_knowledge_points p
          JOIN knowledge_point_evidence e ON e.point_id = p.id
          JOIN chunks c ON c.id = e.chunk_id
         WHERE p.notebook_id = :notebook_id
           AND c.file_id = :file_id
      ) picked
     WHERE rn = 1
     ORDER BY point_id, chunk_index, chunk_id
"""

CHUNKS_SQL = """
    SELECT c.id, c.file_id, c.chunk_index, c.content,
           c.page_number, c.section_idx, c.heading_path,
           f.original_filename AS doc_title
    FROM chunks c
    JOIN files f ON f.id = c.file_id
    WHERE c.file_id = :file_id
      AND c.content IS NOT NULL
    ORDER BY c.chunk_index, c.id
"""

STATE_SQL = """
    SELECT status, extracted_at, batch_total, batch_done,
           truncated, retry_count, chunks_fingerprint,
           error_message
    FROM notebook_knowledge_extractions
    WHERE notebook_id = :notebook_id AND file_id = :file_id
"""

POINT_IDS_SQL = f"""
    SELECT {dialect.cast("p.id", "text")}       AS point_id,
           MIN(c.chunk_index) AS first_index
      FROM notebook_knowledge_points p
      JOIN knowledge_point_evidence e ON e.point_id = p.id
      JOIN chunks c ON c.id = e.chunk_id
     WHERE p.notebook_id = :notebook_id
       AND c.file_id = :file_id
     GROUP BY p.id, p.name
     ORDER BY first_index, p.name
"""

POINT_CANDIDATES_SQL = f"""
    WITH sets_ordered AS (
        SELECT id,
               ROW_NUMBER() OVER (ORDER BY created_at DESC, id DESC) AS set_index
          FROM quiz_sets
         WHERE notebook_id = :notebook_id
           AND id <> :set_id
    ),
    attempts AS (
        SELECT k.point_id AS point_id,
               h.is_correct,
               ROW_NUMBER() OVER (
                   PARTITION BY k.point_id
                   ORDER BY h.created_at DESC, h.attempt_number DESC
               ) AS rn
          FROM user_quiz_history h
          JOIN quizzes q ON q.id = h.quiz_id
          JOIN quiz_set_knowledge_points k ON k.id = q.knowledge_point_id
         WHERE h.user_id = :user_id
           AND h.notebook_id = :notebook_id
           AND h.judge_status = 'done'
           AND k.point_id IS NOT NULL
    ),
    recent AS (
        SELECT point_id,
               SUM(CASE WHEN NOT is_correct THEN 1 ELSE 0 END) AS wrong,
               COUNT(*) AS n
          FROM attempts
         WHERE rn <= :window
         GROUP BY point_id
    ),
    used AS (
        SELECT k.point_id AS point_id,
               MIN(so.set_index) AS sets_since_last_use,
               COUNT(*)          AS used_count
          FROM quizzes q
          JOIN quiz_set_knowledge_points k ON k.id = q.knowledge_point_id
          LEFT JOIN sets_ordered so ON so.id = q.set_id
         WHERE k.point_id IS NOT NULL
         GROUP BY k.point_id
    ),
    ev AS (
        SELECT e.point_id AS point_id,
               c.file_id   AS file_id,
               c.section_idx AS section_idx,
               c.page_number AS page_number,
               c.heading_path AS heading_path,
               ROW_NUMBER() OVER (
                   PARTITION BY e.point_id ORDER BY c.chunk_index, c.id
               ) AS rn
          FROM knowledge_point_evidence e
          JOIN chunks c ON c.id = e.chunk_id
         WHERE {dialect.any_list("c.file_id", ":file_ids", cast="uuid")}
    )
    SELECT {dialect.cast("nkp.id", "text")}       AS point_id,
           nkp.name                              AS name,
           COALESCE(r.wrong, 0)                  AS wrong,
           COALESCE(r.n, 0)                      AS n,
           COALESCE(u.sets_since_last_use, 0)    AS sets_since_last_use,
           COALESCE(u.used_count, 0)             AS used_count,
           {dialect.cast("ev.file_id", "text")}   AS file_id,
           ev.section_idx                        AS section_idx,
           ev.page_number                        AS page,
           ev.heading_path                       AS heading_path
      FROM notebook_knowledge_points nkp
      LEFT JOIN recent r ON r.point_id = nkp.id
      LEFT JOIN used   u ON u.point_id = nkp.id
      JOIN ev ON ev.point_id = nkp.id AND ev.rn = 1
     WHERE nkp.notebook_id = :notebook_id
"""

POINT_EVIDENCE_SQL = f"""
    SELECT {dialect.cast("e.point_id", "text")} AS point_id,
           {dialect.cast("c.id", "text")}       AS chunk_id,
           {dialect.cast("c.file_id", "text")}  AS file_id,
           c.page_number    AS page_number,
           c.section_idx    AS section_idx,
           c.heading_path   AS heading_path,
           c.content        AS content,
           COALESCE(nf.display_name, f.original_filename) AS doc_title
      FROM knowledge_point_evidence e
      JOIN chunks c ON c.id = e.chunk_id
      JOIN files f ON f.id = c.file_id
      LEFT JOIN notebook_files nf ON nf.file_id = c.file_id
           AND nf.notebook_id = :notebook_id
     WHERE {dialect.any_list("e.point_id", ":point_ids", cast="uuid")}
       AND {dialect.any_list("c.file_id", ":file_ids", cast="uuid")}
     ORDER BY e.point_id, c.chunk_index, c.id
"""

_HAS_TEXT_SQL = dialect.has_text("c.content")

FINGERPRINT_EMPTY = "0:0:-1"

CHUNK_FINGERPRINT_SQL = f"""
    SELECT coalesce(f.chunker_version, 0)                       AS version,
           count(c.id) FILTER (WHERE {_HAS_TEXT_SQL})           AS n,
           coalesce(
               max(c.chunk_index) FILTER (WHERE {_HAS_TEXT_SQL}),
               -1
           )                                                    AS max_idx
      FROM files f
      LEFT JOIN chunks c ON c.file_id = f.id
     WHERE f.id = :file_id
     GROUP BY f.chunker_version
"""


async def chunk_fingerprint(session, file_id: uuid.UUID) -> str:
    row = (
        await session.execute(
            text(CHUNK_FINGERPRINT_SQL), {"file_id": dialect.uuid_param(file_id)}
        )
    ).mappings().first()
    if row is None:
        return FINGERPRINT_EMPTY
    max_idx = row["max_idx"]
    return (
        f"{int(row['version'] or 0)}:{int(row['n'] or 0)}"
        f":{int(max_idx if max_idx is not None else -1)}"
    )




REPLACE_EVIDENCE_SQL = """
    DELETE FROM knowledge_point_evidence
     WHERE point_id IN (
               SELECT p.id
                 FROM notebook_knowledge_points p
                WHERE p.notebook_id = :notebook_id
           )
       AND chunk_id IN (
               SELECT c.id FROM chunks c WHERE c.file_id = :file_id
           )
"""

_POINT_ALIASES = "notebook_knowledge_points.aliases"
_ALIASES_ALREADY_THERE = dialect.json_array_contains(_POINT_ALIASES, "EXCLUDED.name")
_ALIASES_APPEND = dialect.json_array_append(_POINT_ALIASES, "EXCLUDED.name")

UPSERT_POINT_SQL = f"""
    INSERT INTO notebook_knowledge_points
        (id, notebook_id, point_key, name, aliases, created_at)
    VALUES
        (:id, :notebook_id, :point_key, :name,
         {dialect.cast("'[]'", "json")}, :created_at)
    ON CONFLICT (notebook_id, point_key) DO UPDATE SET
        aliases = CASE
            WHEN notebook_knowledge_points.name = EXCLUDED.name
                THEN notebook_knowledge_points.aliases
            WHEN {_ALIASES_ALREADY_THERE}
                THEN notebook_knowledge_points.aliases
            ELSE {_ALIASES_APPEND}
        END
    RETURNING id, name
"""

ADD_EVIDENCE_SQL = """
    INSERT INTO knowledge_point_evidence (id, point_id, chunk_id, created_at)
    VALUES (:id, :point_id, :chunk_id, :created_at)
    ON CONFLICT (point_id, chunk_id) DO NOTHING
"""

GC_ORPHAN_POINTS_SQL = """
    DELETE FROM notebook_knowledge_points AS p
     WHERE p.notebook_id = :notebook_id
       AND NOT EXISTS (
           SELECT 1 FROM knowledge_point_evidence e WHERE e.point_id = p.id
       )
"""

RECORD_SUCCESS_SQL = """
    INSERT INTO notebook_knowledge_extractions
        (notebook_id, file_id, status, extracted_at, batch_total,
         batch_done, truncated, retry_count, chunks_fingerprint,
         error_message)
    VALUES
        (:notebook_id, :file_id, :status, :extracted_at, :batch_total,
         :batch_done, :truncated, 0, :fingerprint, NULL)
    ON CONFLICT (notebook_id, file_id) DO UPDATE SET
        status = EXCLUDED.status,
        extracted_at = EXCLUDED.extracted_at,
        batch_total = EXCLUDED.batch_total,
        batch_done = EXCLUDED.batch_done,
        truncated = EXCLUDED.truncated,
        retry_count = 0,
        chunks_fingerprint = EXCLUDED.chunks_fingerprint,
        error_message = NULL
"""

OVERWRITE_STATE_SQL = """
    INSERT INTO notebook_knowledge_extractions
        (notebook_id, file_id, status, extracted_at, batch_total,
         batch_done, truncated, retry_count, chunks_fingerprint,
         error_message)
    VALUES
        (:notebook_id, :file_id, :status, NULL, :batch_total,
         :batch_done, :truncated, 0, :fingerprint, :error_message)
    ON CONFLICT (notebook_id, file_id) DO UPDATE SET
        status = EXCLUDED.status,
        extracted_at = NULL,
        batch_total = EXCLUDED.batch_total,
        batch_done = EXCLUDED.batch_done,
        truncated = EXCLUDED.truncated,
        chunks_fingerprint = EXCLUDED.chunks_fingerprint,
        error_message = EXCLUDED.error_message
"""

RECORD_FAILURE_SQL = """
    INSERT INTO notebook_knowledge_extractions
        (notebook_id, file_id, status, extracted_at, batch_total,
         batch_done, truncated, retry_count, chunks_fingerprint,
         error_message)
    VALUES
        (:notebook_id, :file_id, :status, NULL, :batch_total,
         :batch_done, :truncated, 1, :fingerprint, :error_message)
    ON CONFLICT (notebook_id, file_id) DO UPDATE SET
        status = EXCLUDED.status,
        extracted_at = NULL,
        batch_total = EXCLUDED.batch_total,
        batch_done = EXCLUDED.batch_done,
        truncated = EXCLUDED.truncated,
        retry_count = notebook_knowledge_extractions.retry_count + 1,
        chunks_fingerprint = EXCLUDED.chunks_fingerprint,
        error_message = EXCLUDED.error_message
"""

GAVE_UP_WHEN_EXHAUSTED_SQL = """
    UPDATE notebook_knowledge_extractions
       SET status = :gave_up
     WHERE notebook_id = :notebook_id
       AND file_id = :file_id
       AND retry_count >= :max_retries
"""

CURRENT_STATUS_SQL = (
    "SELECT status FROM notebook_knowledge_extractions"
    " WHERE notebook_id = :notebook_id AND file_id = :file_id"
)

MARK_GAVE_UP_SQL = """
    UPDATE notebook_knowledge_extractions
       SET status = :gave_up,
           extracted_at = NULL,
           chunks_fingerprint = COALESCE(
               chunks_fingerprint, :fingerprint
           ),
           error_message = COALESCE(error_message, :error)
     WHERE notebook_id = :notebook_id AND file_id = :file_id
"""


class KnowledgePointRepository:


    async def list_contributions(
        self, session, *, notebook_id: uuid.UUID, file_id: uuid.UUID
    ) -> list[dict]:
        rows = (
            await session.execute(
                text(CONTRIBUTIONS_SQL),
                {
                    "notebook_id": dialect.uuid_param(notebook_id),
                    "file_id": dialect.uuid_param(file_id),
                },
            )
        ).mappings().all()
        return [dict(row) for row in rows]

    async def list_chunks(self, session, file_id: uuid.UUID) -> list[dict]:
        rows = (
            await session.execute(
                text(CHUNKS_SQL), {"file_id": dialect.uuid_param(file_id)}
            )
        ).mappings().all()
        return [dict(row) for row in rows]

    async def get_extraction_state(
        self, session, *, notebook_id: uuid.UUID, file_id: uuid.UUID
    ) -> dict | None:
        row = (
            await session.execute(
                text(STATE_SQL),
                {
                    "notebook_id": dialect.uuid_param(notebook_id),
                    "file_id": dialect.uuid_param(file_id),
                },
            )
        ).mappings().first()
        return dict(row) if row is not None else None

    async def list_contributed_point_ids(
        self, session, *, notebook_id: uuid.UUID, file_id: uuid.UUID
    ) -> list[str]:
        rows = (
            await session.execute(
                text(POINT_IDS_SQL),
                {
                    "notebook_id": dialect.uuid_param(notebook_id),
                    "file_id": dialect.uuid_param(file_id),
                },
            )
        ).all()
        return [str(row[0]) for row in rows]

    async def point_candidates(
        self,
        session,
        *,
        set_id: uuid.UUID,
        notebook_id: uuid.UUID,
        user_id: str,
        file_ids: Sequence[str],
        weakness_window: int,
    ) -> list[dict]:
        rows = (
            (
                await session.execute(
                    text(POINT_CANDIDATES_SQL),
                    {
                        "notebook_id": dialect.uuid_param(notebook_id),
                        "user_id": user_id,
                        "file_ids": dialect.any_param(list(file_ids)),
                        "set_id": dialect.uuid_param(set_id),
                        "window": int(weakness_window),
                    },
                )
            )
            .mappings()
            .all()
        )
        return [dict(row) for row in rows]

    async def point_evidence(
        self,
        session,
        *,
        point_ids: Sequence[str],
        file_ids: Sequence[str],
        notebook_id: uuid.UUID,
    ) -> list[dict]:
        rows = (
            (
                await session.execute(
                    text(POINT_EVIDENCE_SQL),
                    {
                        "point_ids": dialect.any_param(list(point_ids)),
                        "file_ids": dialect.any_param(list(file_ids)),
                        "notebook_id": dialect.uuid_param(notebook_id),
                    },
                )
            )
            .mappings()
            .all()
        )
        return [dict(row) for row in rows]


    async def lock_notebook(self, session, notebook_id: uuid.UUID) -> None:
        await session.execute(text(ADVISORY_LOCK_SQL), {"key": str(notebook_id)})

    async def replace_evidence(
        self, session, *, notebook_id: uuid.UUID, file_id: uuid.UUID
    ) -> None:
        await session.execute(
            text(REPLACE_EVIDENCE_SQL),
            {
                "notebook_id": dialect.uuid_param(notebook_id),
                "file_id": dialect.uuid_param(file_id),
            },
        )

    async def upsert_point(
        self,
        session,
        *,
        point_id: uuid.UUID,
        notebook_id: uuid.UUID,
        point_key: str,
        name: str,
        created_at: datetime,
    ) -> dict:
        row = (
            await session.execute(
                text(UPSERT_POINT_SQL),
                {
                    "id": dialect.uuid_param(point_id),
                    "notebook_id": dialect.uuid_param(notebook_id),
                    "point_key": point_key,
                    "name": name,
                    "created_at": created_at,
                },
            )
        ).mappings().first()
        return dict(row)

    async def add_evidence(
        self,
        session,
        *,
        evidence_id: uuid.UUID,
        point_id: uuid.UUID,
        chunk_id: uuid.UUID,
        created_at: datetime,
    ) -> None:
        await session.execute(
            text(ADD_EVIDENCE_SQL),
            {
                "id": dialect.uuid_param(evidence_id),
                "point_id": dialect.uuid_param(point_id),
                "chunk_id": dialect.uuid_param(chunk_id),
                "created_at": created_at,
            },
        )

    async def gc_orphan_points(self, session, notebook_id: uuid.UUID) -> None:
        await session.execute(
            text(GC_ORPHAN_POINTS_SQL),
            {"notebook_id": dialect.uuid_param(notebook_id)},
        )

    async def record_success(
        self,
        session,
        *,
        notebook_id: uuid.UUID,
        file_id: uuid.UUID,
        status: str,
        extracted_at: datetime,
        batch_total: int,
        batch_done: int,
        truncated: bool,
        fingerprint: str | None,
    ) -> None:
        await session.execute(
            text(RECORD_SUCCESS_SQL),
            {
                "notebook_id": dialect.uuid_param(notebook_id),
                "file_id": dialect.uuid_param(file_id),
                "status": status,
                "extracted_at": extracted_at,
                "batch_total": batch_total,
                "batch_done": batch_done,
                "truncated": truncated,
                "fingerprint": fingerprint,
            },
        )

    async def overwrite_state(
        self,
        session,
        *,
        notebook_id: uuid.UUID,
        file_id: uuid.UUID,
        status: str,
        batch_total: int,
        batch_done: int,
        truncated: bool,
        fingerprint: str | None,
        error_message: str | None,
    ) -> None:
        await session.execute(
            text(OVERWRITE_STATE_SQL),
            {
                "notebook_id": dialect.uuid_param(notebook_id),
                "file_id": dialect.uuid_param(file_id),
                "status": status,
                "batch_total": batch_total,
                "batch_done": batch_done,
                "truncated": truncated,
                "fingerprint": fingerprint,
                "error_message": error_message,
            },
        )

    async def record_failure(
        self,
        session,
        *,
        notebook_id: uuid.UUID,
        file_id: uuid.UUID,
        status: str,
        error_message: str | None,
        batch_total: int,
        batch_done: int,
        truncated: bool,
        fingerprint: str | None,
        gave_up_status: str,
        max_retries: int,
    ) -> str:
        await session.execute(
            text(RECORD_FAILURE_SQL),
            {
                "notebook_id": dialect.uuid_param(notebook_id),
                "file_id": dialect.uuid_param(file_id),
                "status": status,
                "batch_total": batch_total,
                "batch_done": batch_done,
                "truncated": truncated,
                "fingerprint": fingerprint,
                "error_message": error_message,
            },
        )
        await session.execute(
            text(GAVE_UP_WHEN_EXHAUSTED_SQL),
            {
                "gave_up": gave_up_status,
                "notebook_id": dialect.uuid_param(notebook_id),
                "file_id": dialect.uuid_param(file_id),
                "max_retries": max_retries,
            },
        )
        final = (
            await session.execute(
                text(CURRENT_STATUS_SQL),
                {
                    "notebook_id": dialect.uuid_param(notebook_id),
                    "file_id": dialect.uuid_param(file_id),
                },
            )
        ).scalar()
        return str(final)

    async def mark_gave_up(
        self,
        session,
        *,
        notebook_id: uuid.UUID,
        file_id: uuid.UUID,
        gave_up_status: str,
        error: str | None,
        fingerprint: str | None,
    ) -> None:
        await session.execute(
            text(MARK_GAVE_UP_SQL),
            {
                "gave_up": gave_up_status,
                "notebook_id": dialect.uuid_param(notebook_id),
                "file_id": dialect.uuid_param(file_id),
                "fingerprint": fingerprint,
                "error": error,
            },
        )


    async def forget_question_links(self, session, *, notebook_id, file_id) -> None:
        await session.execute(
            text(
                """
                DELETE FROM knowledge_point_evidence
                 WHERE exam_question_id IN (
                           SELECT id FROM exam_questions WHERE file_id = :file_id
                       )
                   AND point_id IN (
                           SELECT id FROM notebook_knowledge_points
                            WHERE notebook_id = :notebook_id
                       )
                """
            ),
            {"file_id": file_id, "notebook_id": notebook_id},
        )

    async def add_question_links(self, session, *, links, created_at) -> None:
        for point_id, question_id in links:
            await session.execute(
                text(
                    """
                    INSERT INTO knowledge_point_evidence
                        (id, point_id, chunk_id, exam_question_id, created_at)
                    VALUES (:id, :point_id, NULL, :question_id, :created_at)
                    ON CONFLICT (point_id, exam_question_id) DO NOTHING
                    """
                ),
                {
                    "id": uuid.uuid4(),
                    "point_id": point_id,
                    "question_id": question_id,
                    "created_at": created_at,
                },
            )
