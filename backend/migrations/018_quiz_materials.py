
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
        "quiz_set_knowledge_points",
        """
        CREATE TABLE IF NOT EXISTS quiz_set_knowledge_points (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            set_id uuid NOT NULL REFERENCES quiz_sets(id) ON DELETE CASCADE,
            file_id uuid NOT NULL REFERENCES files(id) ON DELETE CASCADE,
            page integer,
            chapter varchar(200) NOT NULL DEFAULT '未标注',
            point varchar(200) NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """,
    ),
)

ALTER_STATEMENTS = (
    """
    ALTER TABLE quizzes
    ADD COLUMN IF NOT EXISTS knowledge_point_id uuid
        REFERENCES quiz_set_knowledge_points(id) ON DELETE SET NULL
    """,
    """
    ALTER TABLE quizzes
    ADD COLUMN IF NOT EXISTS source_file_id uuid REFERENCES files(id) ON DELETE SET NULL
    """,
    "ALTER TABLE quiz_sets ADD COLUMN IF NOT EXISTS source_file_ids jsonb",
    "ALTER TABLE quiz_sets ADD COLUMN IF NOT EXISTS topic varchar(200)",
)

INDEX_STATEMENTS = (
    """
    CREATE INDEX IF NOT EXISTS idx_quiz_set_knowledge_points_set
    ON quiz_set_knowledge_points(set_id)
    """,
    "CREATE INDEX IF NOT EXISTS idx_quizzes_knowledge_point ON quizzes(knowledge_point_id)",
)


@dataclass
class MigrationReport:
    executed: bool
    created: list[str] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)


async def _add_column(session, table: str, column: str, statement: str) -> bool:
    existed = (
        await session.execute(
            text(
                """
                SELECT 1 FROM information_schema.columns
                WHERE table_name = :table AND column_name = :column
                """
            ),
            {"table": table, "column": column},
        )
    ).scalar()
    await session.execute(text(statement))
    return existed is None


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

        for column, table, statement in (
            ("knowledge_point_id", "quizzes", ALTER_STATEMENTS[0]),
            ("source_file_id", "quizzes", ALTER_STATEMENTS[1]),
            ("source_file_ids", "quiz_sets", ALTER_STATEMENTS[2]),
            ("topic", "quiz_sets", ALTER_STATEMENTS[3]),
        ):
            if await _add_column(session, table, column, statement):
                report.columns.append(f"{table}.{column}")

        for statement in INDEX_STATEMENTS:
            await session.execute(text(statement))

        await session.commit()

    logger.info("migration_018_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    print(
        "\n知识点表已就绪：quiz_set_knowledge_points 建好，"
        "quizzes 挂上 knowledge_point_id / source_file_id，"
        "quiz_sets 挂上 source_file_ids / topic（老数据一律留空）。"
    )


if __name__ == "__main__":
    main()
