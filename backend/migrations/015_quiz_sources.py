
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

TABLES = ("material_quiz", "past_exam_quiz")

COLUMNS = ("source_chunk_ids", "source_pages")

ADD_COLUMN_SQL = "ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} jsonb"


@dataclass
class MigrationReport:
    executed: bool
    columns: list[str]


async def apply(session_factory=get_session) -> MigrationReport:
    added: list[str] = []
    async with session_factory() as session:
        for table in TABLES:
            for column in COLUMNS:
                await session.execute(
                    text(ADD_COLUMN_SQL.format(table=table, column=column))
                )
                added.append(f"{table}.{column}")
        await session.commit()

    report = MigrationReport(executed=True, columns=added)
    logger.info("migration_015_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    print("\n题目出处两列已就绪（material_quiz / past_exam_quiz）。")


if __name__ == "__main__":
    main()
