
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

COLUMN = "stages"


async def up() -> bool:
    async with get_session() as session:
        exists = (
            await session.execute(
                text(
                    "SELECT 1 FROM information_schema.columns "
                    "WHERE table_name = 'messages' AND column_name = :col"
                ),
                {"col": COLUMN},
            )
        ).first()
        if exists:
            logger.info("migration_003_skipped", reason="column_exists")
            return False
        await session.execute(text(f"ALTER TABLE messages ADD COLUMN {COLUMN} JSONB"))
    logger.info("migration_003_applied")
    return True


async def down() -> None:
    async with get_session() as session:
        await session.execute(text(f"ALTER TABLE messages DROP COLUMN IF EXISTS {COLUMN}"))
    logger.info("migration_003_reverted")


async def main() -> None:
    added = await up()
    print(f"messages.stages: {'已新增' if added else '已存在，跳过'}")


if __name__ == "__main__":
    asyncio.run(main())
