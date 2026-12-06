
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

TABLE = "user_quiz_history"

ADD_COLUMN_STATEMENTS = (
    f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS judge_status"
    " varchar(10) NOT NULL DEFAULT 'done'",
    f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS judge_reason text",
    f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS judge_confidence smallint",
)

ADDED_COLUMNS = (
    (TABLE, "judge_status"),
    (TABLE, "judge_reason"),
    (TABLE, "judge_confidence"),
)

RELAXED_COLUMNS = (TABLE, "is_correct"), (TABLE, "correct_answer")


@dataclass
class MigrationReport:
    executed: bool
    columns: list[str] = field(default_factory=list)
    nullable: list[str] = field(default_factory=list)


async def _column_exists(session, table: str, column: str) -> bool:
    return (
        await session.execute(
            text(
                "SELECT 1 FROM information_schema.columns"
                " WHERE table_name = :table AND column_name = :column"
            ),
            {"table": table, "column": column},
        )
    ).scalar() is not None


async def _is_nullable(session, table: str, column: str) -> bool:
    value = (
        await session.execute(
            text(
                "SELECT is_nullable FROM information_schema.columns"
                " WHERE table_name = :table AND column_name = :column"
            ),
            {"table": table, "column": column},
        )
    ).scalar()
    return value == "YES"


async def apply(session_factory=get_session) -> MigrationReport:
    report = MigrationReport(executed=True)

    async with session_factory() as session:
        if not await _column_exists(session, TABLE, "is_correct"):
            raise RuntimeError(
                f"{TABLE} 不存在：请先跑 001_notebooks.py 与 016_quiz_sets.py"
            )

        for (table, column), statement in zip(ADDED_COLUMNS, ADD_COLUMN_STATEMENTS):
            if not await _column_exists(session, table, column):
                report.columns.append(f"{table}.{column}")
            await session.execute(text(statement))

        for table, column in RELAXED_COLUMNS:
            if await _is_nullable(session, table, column):
                continue
            await session.execute(
                text(f"ALTER TABLE {table} ALTER COLUMN {column} DROP NOT NULL")
            )
            report.nullable.append(f"{table}.{column}")

        await session.commit()

    logger.info("migration_024_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    print(
        "\n判卷口径已就绪：未判的行 is_correct 为 NULL / judge_status='pending'；"
        "老数据保持 'done'，不回填。"
    )


if __name__ == "__main__":
    main()
