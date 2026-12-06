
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

ALTER_STATEMENTS = (
    "ALTER TABLE quiz_sets ADD COLUMN IF NOT EXISTS owner varchar(80)",
    "ALTER TABLE quiz_sets ADD COLUMN IF NOT EXISTS lease_token bigint NOT NULL DEFAULT 0",
    "ALTER TABLE quiz_sets ADD COLUMN IF NOT EXISTS lease_expires_at timestamptz",
    "ALTER TABLE quiz_sets ADD COLUMN IF NOT EXISTS lease_reclaims integer NOT NULL DEFAULT 0",
    "ALTER TABLE quiz_sets ADD COLUMN IF NOT EXISTS next_visible_at timestamptz",
    "ALTER TABLE quiz_sets ADD COLUMN IF NOT EXISTS manual_next_visible_at timestamptz",
)

COLUMNS = (
    "owner",
    "lease_token",
    "lease_expires_at",
    "lease_reclaims",
    "next_visible_at",
    "manual_next_visible_at",
)


@dataclass
class MigrationReport:
    executed: bool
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
        for column, statement in zip(COLUMNS, ALTER_STATEMENTS):
            if await _add_column(session, "quiz_sets", column, statement):
                report.columns.append(f"quiz_sets.{column}")

        await session.commit()

    logger.info("migration_019_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    print(
        "\n租约列已就绪：quiz_sets 挂上 owner / lease_token / lease_expires_at / "
        "lease_reclaims / next_visible_at / manual_next_visible_at"
        "（老数据一律留 NULL / 0，不回填）。"
    )


if __name__ == "__main__":
    main()
