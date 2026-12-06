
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

ADD_COLUMN = "ALTER TABLE quizzes ADD COLUMN IF NOT EXISTS slot integer"

BACKFILL = """
WITH targets AS (
  SELECT q.id,
         (SELECT COALESCE(max(slot), -1) FROM quizzes WHERE set_id = q.set_id) AS base,
         row_number() OVER (PARTITION BY q.set_id ORDER BY q.created_at, q.id) AS rn
    FROM quizzes q
   WHERE q.slot IS NULL
)
UPDATE quizzes q
   SET slot = (t.base + t.rn)::int
  FROM targets t
 WHERE q.id = t.id
   AND q.slot IS NULL
"""

CREATE_INDEX = (
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_quizzes_set_slot ON quizzes (set_id, slot)"
)

ADD_CHECK = """
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'quizzes_slot_non_negative'
    ) THEN
        ALTER TABLE quizzes
          ADD CONSTRAINT quizzes_slot_non_negative CHECK (slot IS NULL OR slot >= 0);
    END IF;
END
$$
"""


@dataclass
class MigrationReport:
    executed: bool
    column_added: bool = False
    backfilled: int = 0
    index_created: bool = False
    constraint_added: bool = False
    out_of_range: list[str] = field(default_factory=list)


async def _column_exists(session, table: str, column: str) -> bool:
    found = (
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
    return found is not None


async def _index_exists(session, name: str) -> bool:
    found = (
        await session.execute(
            text("SELECT 1 FROM pg_indexes WHERE indexname = :name"), {"name": name}
        )
    ).scalar()
    return found is not None


async def _out_of_range(session) -> list[str]:
    rows = (
        await session.execute(
            text(
                """
                SELECT DISTINCT q.set_id::text AS set_id
                  FROM quizzes q JOIN quiz_sets s ON s.id = q.set_id
                 WHERE q.slot >= s.requested_count
                 ORDER BY 1
                """
            )
        )
    ).scalars().all()
    return [str(row) for row in rows]


async def apply(session_factory=get_session) -> MigrationReport:
    report = MigrationReport(executed=True)

    async with session_factory() as session:
        report.column_added = not await _column_exists(session, "quizzes", "slot")
        await session.execute(text(ADD_COLUMN))

        result = await session.execute(text(BACKFILL))
        report.backfilled = result.rowcount or 0

        report.index_created = not await _index_exists(session, "ux_quizzes_set_slot")
        await session.execute(text(CREATE_INDEX))

        constraint = (
            await session.execute(
                text(
                    "SELECT 1 FROM pg_constraint "
                    "WHERE conname = 'quizzes_slot_non_negative'"
                )
            )
        ).scalar()
        report.constraint_added = constraint is None
        await session.execute(text(ADD_CHECK))

        report.out_of_range = await _out_of_range(session)
        await session.commit()

    logger.info("migration_020_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    if report.out_of_range:
        print(
            f"\n⚠ {len(report.out_of_range)} 套卡的行数超过 requested_count，回填给出了"
            "越界位置：这些位置不计入任何空位、但计入 COUNT，卡片按 n >= requested 收尾。"
        )
    print(
        "\n槽位已就绪：quizzes.slot（可空）+ ux_quizzes_set_slot + "
        "quizzes_slot_non_negative。"
    )


if __name__ == "__main__":
    main()
