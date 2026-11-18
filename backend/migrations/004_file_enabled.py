"""004_file_enabled：给 notebook_files 加 is_enabled 列。

原先把文档的「勾选」整个删掉了——进入笔记本即使用其中全部文件。这解决了
「不勾 = 全量检索」的拧巴语义，但也砍掉了「先放着但不用」的能力：想临时排除
一份文件只能删掉它，而删掉会连带影响其他引用同一份内容的笔记本。

正确语义（与 NotebookLM 一致）：**默认启用，取消勾选才排除**。

幂等性：先查 information_schema 再决定是否 ALTER。

用法：
    cd backend
    .venv\\Scripts\\python.exe migrations/004_file_enabled.py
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

TABLE = "notebook_files"
COLUMN = "is_enabled"


async def up() -> bool:
    async with get_session() as session:
        exists = (
            await session.execute(
                text(
                    "SELECT 1 FROM information_schema.columns "
                    "WHERE table_name = :t AND column_name = :c"
                ),
                {"t": TABLE, "c": COLUMN},
            )
        ).first()
        if exists:
            logger.info("migration_004_skipped", reason="column_exists")
            return False
        # DEFAULT true：历史数据自动视为启用，与「默认全部参与检索」一致
        await session.execute(
            text(f"ALTER TABLE {TABLE} ADD COLUMN {COLUMN} BOOLEAN NOT NULL DEFAULT true")
        )
    logger.info("migration_004_applied")
    return True


async def down() -> None:
    async with get_session() as session:
        await session.execute(
            text(f"ALTER TABLE {TABLE} DROP COLUMN IF EXISTS {COLUMN}")
        )
    logger.info("migration_004_reverted")


async def main() -> None:
    added = await up()
    print(f"{TABLE}.{COLUMN}: {'已新增' if added else '已存在，跳过'}")


if __name__ == "__main__":
    asyncio.run(main())
