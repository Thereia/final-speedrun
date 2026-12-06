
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

LEGACY_TABLES = ("document_chunks", "documents", "sessions", "conversation_checkpoints")


@dataclass
class DropReport:

    rows_before: dict[str, int] = field(default_factory=dict)
    dropped: list[str] = field(default_factory=list)
    already_absent: list[str] = field(default_factory=list)


async def drop_legacy_tables(session_factory=get_session) -> DropReport:
    report = DropReport()

    async with session_factory() as session:
        for table in LEGACY_TABLES:
            exists = (
                await session.execute(
                    text("SELECT to_regclass(:name)"), {"name": table}
                )
            ).scalar()

            if exists is None:
                report.already_absent.append(table)
                report.rows_before[table] = 0
                continue

            report.rows_before[table] = (
                await session.execute(text(f"SELECT COUNT(*) FROM {table}"))
            ).scalar_one()
            await session.execute(text(f"DROP TABLE {table}"))
            report.dropped.append(table)

    logger.info("migration_002_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(drop_legacy_tables())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
