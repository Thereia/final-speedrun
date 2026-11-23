"""010_file_categories：文件分两类——课件（material）与试卷/作业（exam）。

课件走向量检索；试卷只存原文、不 embedding，由聊天里的 read_document 工具读取。
去重键从 (user_id, sha256) 改成 (user_id, sha256, category)：同一份文件按两种
用途上传时各存一份，避免「先当试卷传、后当课件用」时没有向量可检索。
"""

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


async def _column_exists(session) -> bool:
    row = (
        await session.execute(
            text(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_name = 'files' AND column_name = 'category'"
            )
        )
    ).first()
    return row is not None


async def _constraint_exists(session, name: str) -> bool:
    row = (
        await session.execute(
            text(
                "SELECT 1 FROM pg_constraint WHERE conname = :name "
                "AND conrelid = 'files'::regclass"
            ),
            {"name": name},
        )
    ).first()
    return row is not None


async def up() -> bool:
    applied = False
    async with get_session() as session:
        if await _column_exists(session):
            logger.info("migration_010_skipped", reason="column_exists")
        else:
            await session.execute(
                text(
                    "ALTER TABLE files ADD COLUMN category VARCHAR(16) "
                    "NOT NULL DEFAULT 'material'"
                )
            )
            applied = True

        if await _constraint_exists(session, "uq_files_user_sha_category"):
            logger.info("migration_010_skipped", reason="new_constraint_exists")
        else:
            await session.execute(
                text("ALTER TABLE files DROP CONSTRAINT IF EXISTS uq_files_user_sha")
            )
            await session.execute(
                text(
                    "ALTER TABLE files ADD CONSTRAINT uq_files_user_sha_category "
                    "UNIQUE (user_id, sha256, category)"
                )
            )
            applied = True

    if applied:
        logger.info("migration_010_applied")
    return applied


async def down() -> None:
    async with get_session() as session:
        await session.execute(
            text("ALTER TABLE files DROP CONSTRAINT IF EXISTS uq_files_user_sha_category")
        )
        await session.execute(
            text(
                "ALTER TABLE files ADD CONSTRAINT uq_files_user_sha "
                "UNIQUE (user_id, sha256)"
            )
        )
        await session.execute(text("ALTER TABLE files DROP COLUMN IF EXISTS category"))
    logger.info("migration_010_reverted")


async def main() -> None:
    added = await up()
    print(f"files.category / uq_files_user_sha_category: {'已新增' if added else '已存在，跳过'}")


if __name__ == "__main__":
    asyncio.run(main())
