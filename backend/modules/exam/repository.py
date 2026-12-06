
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Sequence

from sqlalchemy import text

from storage import dialect
from storage.queries import ADVISORY_LOCK_SQL


class ExamRepository:


    async def file(self, session, file_id: uuid.UUID) -> dict | None:
        row = (
            await session.execute(
                text(
                    "SELECT id, file_path, doc_type, exam_layout FROM files "
                    "WHERE id = :file_id"
                ),
                {"file_id": file_id},
            )
        ).mappings().first()
        return dict(row) if row else None

    async def layouts(
        self, session, file_ids: Sequence[uuid.UUID]
    ) -> dict[str, str | None]:
        rows = (
            await session.execute(
                text(
                    "SELECT id, exam_layout FROM files "
                    f"WHERE {dialect.any_list('id', ':ids')}"
                ),
                {"ids": dialect.any_param(file_ids)},
            )
        ).all()
        return {str(row[0]): row[1] for row in rows}


    async def page_extractions(self, session, file_id: uuid.UUID) -> list[dict]:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT page_number, status, page_role, retry_count, questions
                      FROM exam_page_extractions
                     WHERE file_id = :file_id
                     ORDER BY page_number
                    """
                ),
                {"file_id": file_id},
            )
        ).mappings().all()
        return [dict(row) for row in rows]

    async def save_page_extraction(
        self,
        session,
        *,
        file_id: uuid.UUID,
        page_number: int,
        status: str,
        page_role: str | None,
        questions: list | None,
        retry_count: int,
        extracted_at: datetime,
        error_message: str | None,
    ) -> None:
        await session.execute(
            text(
                f"""
                INSERT INTO exam_page_extractions
                    (file_id, page_number, status, page_role, questions,
                     retry_count, extracted_at, error_message)
                VALUES (:file_id, :page_number, :status, :page_role,
                        {dialect.cast(':questions', 'json')}, :retry_count, :extracted_at,
                        :error_message)
                ON CONFLICT (file_id, page_number) DO UPDATE SET
                    status = EXCLUDED.status,
                    page_role = EXCLUDED.page_role,
                    questions = EXCLUDED.questions,
                    retry_count = EXCLUDED.retry_count,
                    extracted_at = EXCLUDED.extracted_at,
                    error_message = EXCLUDED.error_message
                """
            ),
            {
                "file_id": file_id,
                "page_number": int(page_number),
                "status": status,
                "page_role": page_role,
                "questions": (
                    None
                    if questions is None
                    else json.dumps(questions, ensure_ascii=False)
                ),
                "retry_count": int(retry_count),
                "extracted_at": extracted_at,
                "error_message": error_message,
            },
        )


    async def replace_questions(
        self, session, file_id: uuid.UUID, rows: list[dict]
    ) -> None:
        await session.execute(
            text("DELETE FROM exam_questions WHERE file_id = :file_id"),
            {"file_id": file_id},
        )
        if not rows:
            return
        now = datetime.now(timezone.utc)
        await session.execute(
            text(
                """
                INSERT INTO exam_questions
                    (id, file_id, number, label, sub_number, stem, answer,
                     page_from, page_to, created_at)
                VALUES (:id, :file_id, :number, :label, :sub_number, :stem, :answer,
                        :page_from, :page_to, :created_at)
                """
            ),
            [
                {
                    "id": uuid.uuid4(),
                    "file_id": file_id,
                    "number": row["number"],
                    "label": row["label"],
                    "sub_number": row["sub_number"],
                    "stem": row["stem"],
                    "answer": row["answer"],
                    "page_from": row["page_from"],
                    "page_to": row["page_to"],
                    "created_at": now,
                }
                for row in rows
            ],
        )

    async def questions(self, session, file_id: uuid.UUID) -> list[dict]:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT id, number, sub_number, stem, page_from
                      FROM exam_questions WHERE file_id = :file_id
                     ORDER BY number, sub_number
                    """
                ),
                {"file_id": file_id},
            )
        ).mappings().all()
        return [dict(row) for row in rows]

    async def question_stats(self, session, file_id: uuid.UUID) -> tuple[int, object]:
        row = (
            await session.execute(
                text(
                    "SELECT count(*) AS count, max(created_at) AS latest "
                    "FROM exam_questions WHERE file_id = :file_id"
                ),
                {"file_id": file_id},
            )
        ).mappings().first()
        if row is None:
            return 0, None
        return int(row["count"] or 0), row["latest"]


    async def lock(self, session, key: object) -> None:
        await session.execute(text(ADVISORY_LOCK_SQL), {"key": str(key)})

    async def forget_classifications(self, session, file_id: uuid.UUID) -> None:
        await session.execute(
            text("DELETE FROM exam_classifications WHERE file_id = :file_id"),
            {"file_id": file_id},
        )



    async def save_classification(
        self,
        session,
        *,
        notebook_id: uuid.UUID,
        file_id: uuid.UUID,
        points_fingerprint: str,
        questions_fingerprint: str,
        classified_at: datetime,
        classified_count: int,
        unclassified_count: int,
    ) -> None:
        await session.execute(
            text(
                """
                INSERT INTO exam_classifications
                    (notebook_id, file_id, points_fingerprint,
                     questions_fingerprint, classified_at, classified_count,
                     unclassified_count)
                VALUES (:notebook_id, :file_id, :points_fingerprint,
                        :questions_fingerprint, :classified_at,
                        :classified_count, :unclassified_count)
                ON CONFLICT (notebook_id, file_id) DO UPDATE SET
                    points_fingerprint = EXCLUDED.points_fingerprint,
                    questions_fingerprint = EXCLUDED.questions_fingerprint,
                    classified_at = EXCLUDED.classified_at,
                    classified_count = EXCLUDED.classified_count,
                    unclassified_count = EXCLUDED.unclassified_count
                """
            ),
            {
                "notebook_id": notebook_id,
                "file_id": file_id,
                "points_fingerprint": points_fingerprint,
                "questions_fingerprint": questions_fingerprint,
                "classified_at": classified_at,
                "classified_count": int(classified_count),
                "unclassified_count": int(unclassified_count),
            },
        )

    async def classification_states(
        self, session, *, notebook_id: uuid.UUID, file_ids: Sequence[str]
    ) -> list[dict]:
        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT {dialect.cast('f.id', 'text')} AS file_id,
                           f.exam_layout AS exam_layout,
                           c.points_fingerprint AS points_fingerprint,
                           c.questions_fingerprint AS questions_fingerprint
                      FROM files f
                      LEFT JOIN exam_classifications c
                        ON c.file_id = f.id AND c.notebook_id = :notebook_id
                     WHERE {dialect.any_list('f.id', ':file_ids', cast='uuid')}
                    """
                ),
                {
                    "notebook_id": notebook_id,
                    "file_ids": dialect.any_param(file_ids),
                },
            )
        ).mappings().all()
        return [dict(row) for row in rows]


    async def points(self, session, notebook_id: uuid.UUID) -> list[dict]:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT id, name FROM notebook_knowledge_points
                     WHERE notebook_id = :notebook_id
                     ORDER BY created_at, id
                    """
                ),
                {"notebook_id": notebook_id},
            )
        ).mappings().all()
        return [dict(row) for row in rows]

    async def has_points(self, session, notebook_id: uuid.UUID) -> bool:
        return bool(
            (
                await session.execute(
                    text(
                        "SELECT 1 FROM notebook_knowledge_points"
                        " WHERE notebook_id = :notebook_id LIMIT 1"
                    ),
                    {"notebook_id": notebook_id},
                )
            ).first()
        )

    async def exam_files(self, session, notebook_id: uuid.UUID) -> list[str]:
        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT {dialect.cast('f.id', 'text')} AS file_id
                      FROM files f
                      JOIN notebook_files nf ON nf.file_id = f.id
                     WHERE nf.notebook_id = :notebook_id
                       AND f.category = 'exam'
                       AND f.exam_layout = 'by_question'
                     ORDER BY f.original_filename, f.id
                    """
                ),
                {"notebook_id": notebook_id},
            )
        ).scalars().all()
        return [row for row in rows if row]


    async def reference_questions(
        self,
        session,
        *,
        notebook_id: uuid.UUID,
        point_ids: Sequence[str],
        limit: int,
    ) -> list[dict]:
        rows = (
            await session.execute(
                text(
                    f"""
                    WITH ranked AS (
                        SELECT e.point_id                  AS point_id,
                               q.number                    AS number,
                               q.sub_number                AS sub_number,
                               q.page_from                 AS page_from,
                               COALESCE(nf.display_name, f.original_filename) AS file_name,
                               ROW_NUMBER() OVER (
                                   PARTITION BY e.point_id
                                   ORDER BY q.number, q.sub_number
                               )                           AS rn
                          FROM knowledge_point_evidence e
                          JOIN exam_questions q ON q.id = e.exam_question_id
                          JOIN files f ON f.id = q.file_id
                          LEFT JOIN notebook_files nf
                            ON nf.file_id = q.file_id
                           AND nf.notebook_id = :notebook_id
                         WHERE {dialect.any_list('e.point_id', ':point_ids', cast='uuid')}
                           AND e.exam_question_id IS NOT NULL
                    )
                    SELECT {dialect.cast('point_id', 'text')} AS point_id,
                           number,
                           sub_number,
                           page_from,
                           file_name
                      FROM ranked
                     WHERE rn <= :limit
                     ORDER BY point_id, number, sub_number
                    """
                ),
                {
                    "notebook_id": notebook_id,
                    "point_ids": dialect.any_param(point_ids),
                    "limit": int(limit),
                },
            )
        ).mappings().all()
        return [dict(row) for row in rows]
