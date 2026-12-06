
from __future__ import annotations

import asyncio
import json
import sys
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

import structlog
from sqlalchemy import text

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from storage.database import get_session  # noqa: E402

logger = structlog.get_logger()

ARCHIVE_NAMESPACE = uuid.UUID("6f1a9b52-5d4c-4e1e-9a8b-0f2f4b3c7d10")

ARCHIVE_TITLE = "迁移归档 · 旧题目"

CREATE_STATEMENTS = (
    (
        "quiz_sets",
        """
        CREATE TABLE IF NOT EXISTS quiz_sets (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            notebook_id uuid NOT NULL
                REFERENCES notebooks(id) ON DELETE CASCADE,
            user_id varchar(255) NOT NULL,
            title varchar(200) NOT NULL,
            source varchar(20) NOT NULL
                CHECK (source IN ('material', 'past_exam')),
            difficulty varchar(10)
                CHECK (difficulty IN ('easy', 'medium', 'hard')),
            requested_count integer NOT NULL,
            generated_count integer NOT NULL DEFAULT 0,
            failed_count integer NOT NULL DEFAULT 0,
            status varchar(20) NOT NULL
                CHECK (status IN ('pending', 'running', 'completed',
                                  'partial', 'failed', 'interrupted')),
            origin varchar(20) NOT NULL DEFAULT 'generated'
                CHECK (origin IN ('generated', 'cloned')),
            error_message text,
            auto_retries_used integer NOT NULL DEFAULT 0,
            created_at timestamptz NOT NULL DEFAULT now(),
            started_at timestamptz,
            completed_at timestamptz,
            heartbeat_at timestamptz
        )
        """,
    ),
    (
        "quizzes",
        """
        CREATE TABLE IF NOT EXISTS quizzes (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            set_id uuid NOT NULL REFERENCES quiz_sets(id) ON DELETE CASCADE,
            question text NOT NULL,
            correct_answer text NOT NULL,
            options jsonb,
            difficulty varchar(10)
                CHECK (difficulty IN ('easy', 'medium', 'hard')),
            source_chunk_ids jsonb,
            source_pages jsonb,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now()
        )
        """,
    ),
)

INDEX_STATEMENTS = (
    "CREATE INDEX IF NOT EXISTS idx_quiz_sets_notebook ON quiz_sets(notebook_id)",
    "CREATE INDEX IF NOT EXISTS idx_quiz_sets_user ON quiz_sets(user_id)",
    "CREATE INDEX IF NOT EXISTS idx_quiz_sets_status ON quiz_sets(status)",
    "CREATE INDEX IF NOT EXISTS idx_quizzes_set ON quizzes(set_id)",
    "CREATE INDEX IF NOT EXISTS idx_quizzes_difficulty ON quizzes(difficulty)",
    "CREATE INDEX IF NOT EXISTS idx_user_quiz_history_quiz ON user_quiz_history(quiz_id)",
    "CREATE INDEX IF NOT EXISTS idx_user_quiz_history_set ON user_quiz_history(set_id)",
    """
    CREATE UNIQUE INDEX IF NOT EXISTS uq_user_quiz_history_quiz_attempt
    ON user_quiz_history(user_id, quiz_id, attempt_number)
    WHERE quiz_id IS NOT NULL
    """,
)

ALTER_STATEMENTS = (
    """
    ALTER TABLE user_quiz_history
    ADD COLUMN IF NOT EXISTS quiz_id uuid REFERENCES quizzes(id) ON DELETE CASCADE
    """,
    """
    ALTER TABLE user_quiz_history
    ADD COLUMN IF NOT EXISTS set_id uuid REFERENCES quiz_sets(id) ON DELETE CASCADE
    """,
    "ALTER TABLE user_quiz_history DROP CONSTRAINT IF EXISTS quiz_id_exactly_one",
    "ALTER TABLE user_quiz_history DROP CONSTRAINT IF EXISTS user_quiz_history_has_quiz",
    """
    ALTER TABLE user_quiz_history ADD CONSTRAINT user_quiz_history_has_quiz CHECK (
        quiz_id IS NOT NULL
        OR (material_quiz_id IS NOT NULL AND past_exam_quiz_id IS NULL)
        OR (material_quiz_id IS NULL AND past_exam_quiz_id IS NOT NULL)
    )
    """,
)

LEGACY_SOURCES = ("material_quiz", "past_exam_quiz")

SOURCE_BY_TABLE = {"material_quiz": "material", "past_exam_quiz": "past_exam"}


@dataclass
class MigrationReport:
    executed: bool
    created: list[str] = field(default_factory=list)
    archive_sets: int = 0
    quizzes_linked: int = 0
    history_linked: int = 0


def _archive_set_id(notebook_id, source: str) -> uuid.UUID:
    return uuid.uuid5(ARCHIVE_NAMESPACE, f"archive:{notebook_id}:{source}")


async def _archive_legacy_quizzes(session) -> tuple[int, int]:
    has_quiz_type = (
        await session.execute(
            text(
                "SELECT 1 FROM information_schema.columns"
                " WHERE table_name = 'quizzes' AND column_name = 'quiz_type'"
            )
        )
    ).scalar() is not None

    type_column = ", quiz_type" if has_quiz_type else ""
    type_value = (
        ",\n                           CASE"
        " WHEN options IS NOT NULL AND jsonb_array_length(options) > 0"
        " THEN 'single_choice' ELSE 'fill_blank' END"
        if has_quiz_type
        else ""
    )

    sets_touched = 0
    linked = 0

    for table in LEGACY_SOURCES:
        source = SOURCE_BY_TABLE[table]
        groups = (
            await session.execute(
                text(
                    f"""
                    SELECT notebook_id, MIN(user_id) AS user_id, COUNT(*) AS n,
                           MIN(created_at) AS first_at, MAX(created_at) AS last_at
                    FROM {table}
                    GROUP BY notebook_id
                    """
                )
            )
        ).mappings().all()

        for group in groups:
            set_id = _archive_set_id(group["notebook_id"], source)
            await session.execute(
                text(
                    """
                    INSERT INTO quiz_sets (
                        id, notebook_id, user_id, title, source, difficulty,
                        requested_count, generated_count, failed_count,
                        status, origin, created_at, completed_at
                    )
                    VALUES (
                        :id, :nb, :uid, :title, :source, NULL,
                        :n, :n, 0, 'completed', 'generated', :created_at, :completed_at
                    )
                    ON CONFLICT (id) DO UPDATE SET
                        user_id = EXCLUDED.user_id,
                        requested_count = EXCLUDED.requested_count,
                        generated_count = EXCLUDED.generated_count
                    """
                ),
                {
                    "id": set_id,
                    "nb": group["notebook_id"],
                    "uid": group["user_id"],
                    "title": ARCHIVE_TITLE,
                    "source": source,
                    "n": group["n"],
                    "created_at": group["first_at"],
                    "completed_at": group["last_at"],
                },
            )
            sets_touched += 1

            result = await session.execute(
                text(
                    f"""
                    INSERT INTO quizzes (
                        id, set_id, question, correct_answer, options, difficulty,
                        source_chunk_ids, source_pages, created_at, updated_at{type_column}
                    )
                    SELECT id, :set_id, question, correct_answer, options, difficulty,
                           source_chunk_ids, source_pages, created_at, updated_at{type_value}
                    FROM {table}
                    WHERE notebook_id = :nb
                    ON CONFLICT (id) DO UPDATE SET set_id = EXCLUDED.set_id
                    """
                ),
                {"set_id": set_id, "nb": group["notebook_id"]},
            )
            linked += result.rowcount or 0

    return sets_touched, linked


async def _link_history(session) -> int:
    result = await session.execute(
        text(
            """
            UPDATE user_quiz_history AS h
            SET quiz_id = q.id, set_id = q.set_id
            FROM quizzes AS q
            WHERE q.id = COALESCE(h.quiz_id, h.material_quiz_id, h.past_exam_quiz_id)
              AND (h.quiz_id IS DISTINCT FROM q.id
                   OR h.set_id IS DISTINCT FROM q.set_id)
            """
        )
    )
    return result.rowcount or 0


async def apply(session_factory=get_session) -> MigrationReport:
    report = MigrationReport(executed=True)

    async with session_factory() as session:
        for table, statement in CREATE_STATEMENTS:
            existed = (
                await session.execute(
                    text("SELECT to_regclass(:name)"), {"name": table}
                )
            ).scalar()
            await session.execute(text(statement))
            if existed is None:
                report.created.append(table)

        for statement in ALTER_STATEMENTS:
            await session.execute(text(statement))

        for statement in INDEX_STATEMENTS:
            await session.execute(text(statement))

        report.archive_sets, report.quizzes_linked = await _archive_legacy_quizzes(
            session
        )
        report.history_linked = await _link_history(session)

        await session.commit()

    logger.info("migration_016_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    print(
        "\n试题集表已就绪：quiz_sets / quizzes 建好，旧题目已归档，"
        "做题历史已挂上 quiz_id 与 set_id（旧表与旧列未动）。"
    )


if __name__ == "__main__":
    main()
