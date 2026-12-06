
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

TABLE = "quizzes"
COLUMN = "quiz_type"

ADD_COLUMN = f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS {COLUMN} varchar(20)"

BACKFILL = f"""
UPDATE {TABLE}
   SET {COLUMN} = CASE
         WHEN options IS NOT NULL AND jsonb_array_length(options) > 0
           THEN 'single_choice'
         ELSE 'fill_blank'
       END
 WHERE {COLUMN} IS NULL
"""

SET_NOT_NULL = f"ALTER TABLE {TABLE} ALTER COLUMN {COLUMN} SET NOT NULL"


@dataclass
class MigrationReport:
    executed: bool
    column_added: bool = False
    backfilled: int = 0
    not_null_added: bool = False
    distribution: dict[str, int] = field(default_factory=dict)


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


async def _distribution(session) -> dict[str, int]:
    rows = (
        await session.execute(
            text(f"SELECT {COLUMN}, count(*) AS n FROM {TABLE} GROUP BY 1 ORDER BY 1")
        )
    ).all()
    return {str(name): int(count) for name, count in rows}


async def apply(session_factory=get_session) -> MigrationReport:
    report = MigrationReport(executed=True)

    async with session_factory() as session:
        if not await _column_exists(session, TABLE, "options"):
            raise RuntimeError(f"{TABLE} 不存在：请先跑 016_quiz_sets.py 与 022")

        report.column_added = not await _column_exists(session, TABLE, COLUMN)
        await session.execute(text(ADD_COLUMN))

        result = await session.execute(text(BACKFILL))
        report.backfilled = result.rowcount or 0

        if await _is_nullable(session, TABLE, COLUMN):
            await session.execute(text(SET_NOT_NULL))
            report.not_null_added = True

        report.distribution = await _distribution(session)
        await session.commit()

    logger.info("migration_030_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    print(
        "\n题型列已就绪：quizzes.quiz_type（varchar(20)，NOT NULL）。"
        "老行按「有没有 options」回填成 single_choice / fill_blank，"
        "没有按 slot 轮转推断。"
    )


if __name__ == "__main__":
    main()
