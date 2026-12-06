
from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

import structlog
from sqlalchemy import text

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from storage.database import get_session  # noqa: E402

logger = structlog.get_logger()

TABLE = "messages"
COLUMN = "file_ids"

DEAD_TABLE = "user_quiz_history"
DEAD_COLUMN = "judge_confidence"

ADD_COLUMN = f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS {COLUMN} jsonb"
DROP_DEAD_COLUMN = f"ALTER TABLE {DEAD_TABLE} DROP COLUMN IF EXISTS {DEAD_COLUMN}"


@dataclass
class MigrationReport:
    executed: bool
    column_added: bool = False
    judge_confidence_dropped: bool = False
    dead_column_skipped: str | None = None
    scoped: int = 0
    unscoped: int = 0


async def _table_exists(session, table: str) -> bool:
    found = (
        await session.execute(
            text(
                "SELECT 1 FROM information_schema.tables"
                " WHERE table_name = :table"
            ),
            {"table": table},
        )
    ).scalar()
    return found is not None


async def _column_exists(session, table: str, column: str) -> bool:
    found = (
        await session.execute(
            text(
                "SELECT 1 FROM information_schema.columns"
                " WHERE table_name = :table AND column_name = :column"
            ),
            {"table": table, "column": column},
        )
    ).scalar()
    return found is not None


async def _scope_distribution(session) -> tuple[int, int]:
    row = (
        await session.execute(
            text(
                f"SELECT count(*) FILTER (WHERE {COLUMN} IS NOT NULL) AS scoped,"
                f"       count(*) FILTER (WHERE {COLUMN} IS NULL) AS unscoped "
                f"FROM {TABLE} WHERE role = 'user'"
            )
        )
    ).one()
    return int(row[0]), int(row[1])


async def apply(session_factory=get_session) -> MigrationReport:
    report = MigrationReport(executed=True)

    async with session_factory() as session:
        if not await _table_exists(session, TABLE):
            raise RuntimeError(f"{TABLE} 不存在：请先跑 001_notebooks.py")

        report.column_added = not await _column_exists(session, TABLE, COLUMN)
        await session.execute(text(ADD_COLUMN))

        if not await _table_exists(session, DEAD_TABLE):
            report.dead_column_skipped = f"{DEAD_TABLE} 不存在（新库由 create_all 建表）"
        elif await _column_exists(session, DEAD_TABLE, DEAD_COLUMN):
            await session.execute(text(DROP_DEAD_COLUMN))
            report.judge_confidence_dropped = True

        report.scoped, report.unscoped = await _scope_distribution(session)
        await session.commit()

    logger.info("migration_031_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    print(
        "\n范围列已就绪：messages.file_ids（jsonb，可空；NULL = 全部资料）。"
        "\nuser_quiz_history.judge_confidence 已删除（024 建的死字段）。"
    )


if __name__ == "__main__":
    main()
