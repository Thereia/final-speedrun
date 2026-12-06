
from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

import structlog
from sqlalchemy import text

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from storage.database import get_session  # noqa: E402

logger = structlog.get_logger()

CREATE_STATEMENTS = (
    (
        "material_quiz",
        """
        CREATE TABLE IF NOT EXISTS material_quiz (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            notebook_id uuid NOT NULL
                REFERENCES notebooks(id) ON DELETE CASCADE,
            user_id varchar(255) NOT NULL,
            question text NOT NULL,
            correct_answer text NOT NULL,
            options jsonb,
            difficulty varchar(10)
                CHECK (difficulty IN ('easy', 'medium', 'hard')),
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now()
        )
        """,
    ),
    (
        "past_exam_quiz",
        """
        CREATE TABLE IF NOT EXISTS past_exam_quiz (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            notebook_id uuid NOT NULL
                REFERENCES notebooks(id) ON DELETE CASCADE,
            user_id varchar(255) NOT NULL,
            question text NOT NULL,
            correct_answer text NOT NULL,
            options jsonb,
            difficulty varchar(10)
                CHECK (difficulty IN ('easy', 'medium', 'hard')),
            exam_name varchar(255),
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now()
        )
        """,
    ),
    (
        "user_quiz_history",
        """
        CREATE TABLE IF NOT EXISTS user_quiz_history (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            material_quiz_id uuid REFERENCES material_quiz(id) ON DELETE CASCADE,
            past_exam_quiz_id uuid REFERENCES past_exam_quiz(id) ON DELETE CASCADE,
            user_id varchar(255) NOT NULL,
            notebook_id uuid NOT NULL
                REFERENCES notebooks(id) ON DELETE CASCADE,
            user_answer text NOT NULL,
            correct_answer text NOT NULL,
            is_correct boolean NOT NULL,
            time_spent_seconds integer NOT NULL,
            attempt_number integer NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT quiz_id_exactly_one CHECK (
                (material_quiz_id IS NOT NULL AND past_exam_quiz_id IS NULL) OR
                (material_quiz_id IS NULL AND past_exam_quiz_id IS NOT NULL)
            ),
            UNIQUE (user_id, material_quiz_id, past_exam_quiz_id, attempt_number)
        )
        """,
    ),
    (
        "quiz_generation_job",
        """
        CREATE TABLE IF NOT EXISTS quiz_generation_job (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            notebook_id uuid NOT NULL
                REFERENCES notebooks(id) ON DELETE CASCADE,
            user_id varchar(255) NOT NULL,
            status varchar(20) NOT NULL
                CHECK (status IN ('pending', 'in_progress', 'completed', 'failed')),
            request_body jsonb NOT NULL,
            total_requested integer NOT NULL,
            total_generated integer NOT NULL DEFAULT 0,
            total_failed integer NOT NULL DEFAULT 0,
            error_message text,
            created_at timestamptz NOT NULL DEFAULT now(),
            completed_at timestamptz
        )
        """,
    ),
)

INDEX_STATEMENTS = (
    "CREATE INDEX IF NOT EXISTS idx_material_quiz_notebook ON material_quiz(notebook_id)",
    "CREATE INDEX IF NOT EXISTS idx_material_quiz_difficulty ON material_quiz(difficulty)",
    "CREATE INDEX IF NOT EXISTS idx_past_exam_quiz_notebook ON past_exam_quiz(notebook_id)",
    "CREATE INDEX IF NOT EXISTS idx_past_exam_quiz_difficulty ON past_exam_quiz(difficulty)",
    "CREATE INDEX IF NOT EXISTS idx_user_quiz_history_user ON user_quiz_history(user_id)",
    "CREATE INDEX IF NOT EXISTS idx_user_quiz_history_material ON user_quiz_history(material_quiz_id)",
    "CREATE INDEX IF NOT EXISTS idx_user_quiz_history_exam ON user_quiz_history(past_exam_quiz_id)",
    "CREATE INDEX IF NOT EXISTS idx_user_quiz_history_created ON user_quiz_history(created_at)",
    "CREATE INDEX IF NOT EXISTS idx_quiz_generation_job_notebook ON quiz_generation_job(notebook_id)",
    "CREATE INDEX IF NOT EXISTS idx_quiz_generation_job_user ON quiz_generation_job(user_id)",
)


@dataclass
class MigrationReport:
    executed: bool
    created: list[str] = field(default_factory=list)
    indexes: list[str] = field(default_factory=list)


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

        for index_stmt in INDEX_STATEMENTS:
            await session.execute(text(index_stmt))
            index_name = index_stmt.split("ON")[0].split("idx_")[-1].strip()
            report.indexes.append(f"idx_{index_name}")

        await session.commit()

    logger.info("migration_013_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    print("\n题目集表已就绪（4 张表 + 10 个索引）。")


if __name__ == "__main__":
    main()
