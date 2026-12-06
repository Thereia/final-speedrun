
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import structlog
from sqlalchemy import text

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from storage.database import get_session  # noqa: E402

logger = structlog.get_logger()

MESSAGES_TABLE = "messages"
RUNS_TABLE = "generation_runs"

MESSAGE_COLUMNS: dict[str, str] = {
    "status": "VARCHAR(16) NOT NULL DEFAULT 'ok'",
    "error_code": "VARCHAR(32)",
}

CREATE_RUNS_SQL = f"""
CREATE TABLE {RUNS_TABLE} (
    id UUID PRIMARY KEY,
    conversation_id UUID NOT NULL,
    message_id UUID UNIQUE,
    status VARCHAR(16) NOT NULL,
    error_code VARCHAR(32),
    attempt_no INTEGER NOT NULL DEFAULT 1,
    first_token_ms INTEGER,
    total_ms INTEGER,
    frame_count INTEGER,
    created_at TIMESTAMP NOT NULL DEFAULT now()
)
"""


async def _column_exists(session, table: str, column: str) -> bool:
    row = (
        await session.execute(
            text(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_name = :t AND column_name = :c"
            ),
            {"t": table, "c": column},
        )
    ).first()
    return row is not None


async def _table_exists(session, table: str) -> bool:
    row = (
        await session.execute(
            text(
                "SELECT 1 FROM information_schema.tables "
                "WHERE table_name = :t AND table_schema = 'public'"
            ),
            {"t": table},
        )
    ).first()
    return row is not None


async def up() -> bool:
    applied = False
    async with get_session() as session:
        for column, definition in MESSAGE_COLUMNS.items():
            if await _column_exists(session, MESSAGES_TABLE, column):
                logger.info(
                    "migration_008_skipped",
                    reason="column_exists",
                    table=MESSAGES_TABLE,
                    column=column,
                )
                continue
            await session.execute(
                text(
                    f"ALTER TABLE {MESSAGES_TABLE} "
                    f"ADD COLUMN {column} {definition}"
                )
            )
            applied = True

        if await _table_exists(session, RUNS_TABLE):
            logger.info("migration_008_skipped", reason="table_exists", table=RUNS_TABLE)
        else:
            await session.execute(text(CREATE_RUNS_SQL))
            applied = True

    if applied:
        logger.info("migration_008_applied")
    return applied


async def down() -> None:
    async with get_session() as session:
        await session.execute(text(f"DROP TABLE IF EXISTS {RUNS_TABLE}"))
        for column in MESSAGE_COLUMNS:
            await session.execute(
                text(f"ALTER TABLE {MESSAGES_TABLE} DROP COLUMN IF EXISTS {column}")
            )
    logger.info("migration_008_reverted")


async def main() -> None:
    applied = await up()
    state = "已新增" if applied else "已存在，跳过"
    print(
        f"{MESSAGES_TABLE}.status / {MESSAGES_TABLE}.error_code / "
        f"{RUNS_TABLE}: {state}"
    )


if __name__ == "__main__":
    asyncio.run(main())
