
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

ALTER_STATEMENTS = (
    """
    ALTER TABLE quiz_generation_job
    ADD COLUMN IF NOT EXISTS quiz_ids jsonb NOT NULL DEFAULT '[]'::jsonb
    """,
)


@dataclass
class MigrationReport:
    executed: bool
    columns: list[str]


async def apply(session_factory=get_session) -> MigrationReport:
    async with session_factory() as session:
        for statement in ALTER_STATEMENTS:
            await session.execute(text(statement))
        await session.commit()

    report = MigrationReport(executed=True, columns=["quiz_ids"])
    logger.info("migration_014_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    print("\nquiz_generation_job.quiz_ids 已就绪。")


if __name__ == "__main__":
    main()
