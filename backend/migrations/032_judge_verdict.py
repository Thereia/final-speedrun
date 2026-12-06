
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
COLUMN = "judge_verdict"

ADD_COLUMN = f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS {COLUMN} varchar(16)"

BACKFILL = f"""
UPDATE {TABLE}
   SET {COLUMN} = CASE WHEN is_correct THEN 'correct' ELSE 'incorrect' END
 WHERE {COLUMN} IS NULL
   AND is_correct IS NOT NULL
"""


@dataclass
class MigrationReport:
    executed: bool
    column_added: bool = False
    backfilled: int = 0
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


async def _distribution(session) -> dict[str, int]:
    rows = (
        await session.execute(
            text(
                f"SELECT COALESCE({COLUMN}, '（未判）') AS verdict, count(*) AS n"
                f" FROM {TABLE} GROUP BY 1 ORDER BY 1"
            )
        )
    ).all()
    return {str(verdict): int(count) for verdict, count in rows}


async def apply(session_factory=get_session) -> MigrationReport:
    report = MigrationReport(executed=True)

    async with session_factory() as session:
        if not await _column_exists(session, TABLE, "is_correct"):
            raise RuntimeError(f"{TABLE} 不存在：请先跑 001_notebooks.py 与 016_quiz_sets.py")

        report.column_added = not await _column_exists(session, TABLE, COLUMN)
        await session.execute(text(ADD_COLUMN))

        result = await session.execute(text(BACKFILL))
        report.backfilled = result.rowcount or 0

        report.distribution = await _distribution(session)
        await session.commit()

    logger.info("migration_032_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    print(
        "\n判卷三档已落库：user_quiz_history.judge_verdict（varchar(16)，可空）。"
        "\n老行按 is_correct 回填成 correct / incorrect；没判出结论的行留 NULL。"
    )


if __name__ == "__main__":
    main()
