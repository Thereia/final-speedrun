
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
    "ALTER TABLE chunks ADD COLUMN IF NOT EXISTS section_idx integer",
    "ALTER TABLE chunks ADD COLUMN IF NOT EXISTS heading_path text",
    "ALTER TABLE files ADD COLUMN IF NOT EXISTS chunker_version"
    " smallint NOT NULL DEFAULT 1",
    "ALTER TABLE files ADD COLUMN IF NOT EXISTS structure_source varchar(16)",
)

COLUMNS = (
    ("chunks", "section_idx"),
    ("chunks", "heading_path"),
    ("files", "chunker_version"),
    ("files", "structure_source"),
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
        for (table, column), statement in zip(COLUMNS, ALTER_STATEMENTS):
            if await _add_column(session, table, column, statement):
                report.columns.append(f"{table}.{column}")

        await session.commit()

    logger.info("migration_021_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    print(
        "\n结构化切分的四列已就绪：chunks.section_idx / chunks.heading_path / "
        "files.chunker_version（默认 1）/ files.structure_source"
        "（老数据一律留 NULL 或 1，不回填）。"
    )


if __name__ == "__main__":
    main()
