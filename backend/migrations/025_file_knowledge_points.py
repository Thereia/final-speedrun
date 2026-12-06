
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

EXTRACTIONS_TABLE = "file_knowledge_extractions"
POINTS_TABLE = "file_knowledge_points"

CREATE_TABLE_STATEMENTS = (
    f"""
    CREATE TABLE IF NOT EXISTS {EXTRACTIONS_TABLE} (
        file_id        uuid PRIMARY KEY REFERENCES files(id) ON DELETE CASCADE,
        status         varchar(16) NOT NULL,
        extracted_at   timestamptz,
        batch_total    smallint NOT NULL DEFAULT 0,
        batch_done     smallint NOT NULL DEFAULT 0,
        truncated      boolean NOT NULL DEFAULT false,
        retry_count    smallint NOT NULL DEFAULT 0,
        error_message  text
    )
    """,
    f"""
    CREATE TABLE IF NOT EXISTS {POINTS_TABLE} (
        id            uuid PRIMARY KEY,
        file_id       uuid NOT NULL REFERENCES files(id) ON DELETE CASCADE,
        point_key     varchar(200) NOT NULL,
        point         varchar(200) NOT NULL,
        chapter       varchar(200) NOT NULL DEFAULT '未标注',
        section_idx   integer,
        section_key   integer GENERATED ALWAYS AS (COALESCE(section_idx, -1)) STORED,
        page          integer,
        order_index   integer NOT NULL,
        created_at    timestamptz NOT NULL
    )
    """,
)

CREATE_INDEX_STATEMENTS = (
    f"""
    CREATE INDEX IF NOT EXISTS ix_file_knowledge_points_file
        ON {POINTS_TABLE} (file_id, order_index)
    """,
    f"""
    CREATE UNIQUE INDEX IF NOT EXISTS uq_file_knowledge_points_file_section_key
        ON {POINTS_TABLE} (file_id, section_key, point_key)
    """,
)

CREATED_TABLES = (EXTRACTIONS_TABLE, POINTS_TABLE)

ALTER_STATEMENTS = (
    f"ALTER TABLE {POINTS_TABLE} ADD COLUMN IF NOT EXISTS chapter"
    " varchar(200) NOT NULL DEFAULT '未标注'",
    f"ALTER TABLE {POINTS_TABLE} ADD COLUMN IF NOT EXISTS section_key integer"
    " GENERATED ALWAYS AS (COALESCE(section_idx, -1)) STORED",
    f"ALTER TABLE {POINTS_TABLE}"
    " DROP CONSTRAINT IF EXISTS uq_file_knowledge_points_file_key",
)


@dataclass
class MigrationReport:
    executed: bool
    tables: list[str] = field(default_factory=list)
    rows: dict[str, int] = field(default_factory=dict)


async def _table_exists(session, table: str) -> bool:
    return (
        await session.execute(
            text("SELECT to_regclass(:table)"),
            {"table": f"public.{table}"},
        )
    ).scalar() is not None


async def apply(session_factory=get_session) -> MigrationReport:
    report = MigrationReport(executed=True)

    async with session_factory() as session:
        if not await _table_exists(session, "files"):
            raise RuntimeError("files 不存在：请先跑 001_notebooks.py 与 011 之后的建库")

        for table, statement in zip(CREATED_TABLES, CREATE_TABLE_STATEMENTS):
            if not await _table_exists(session, table):
                report.tables.append(table)
            await session.execute(text(statement))

        for statement in ALTER_STATEMENTS:
            await session.execute(text(statement))

        for statement in CREATE_INDEX_STATEMENTS:
            await session.execute(text(statement))

        for table in CREATED_TABLES:
            report.rows[table] = int(
                (await session.execute(text(f"SELECT count(*) FROM {table}"))).scalar()
                or 0
            )

        await session.commit()

    logger.info("migration_025_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    print(
        "\n文件级知识点缓存已就绪：file_knowledge_extractions / file_knowledge_points。"
    )


if __name__ == "__main__":
    main()
