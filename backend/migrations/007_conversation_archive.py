"""007_conversation_archive：给 conversations 加 archived_at 列。

会话越攒越多，不再用的会话会一直挤在左侧栏里。归档把它们收进「已归档」分组，
但**一条数据都不删**：消息照旧能读，会话也照旧出现在会话列表接口里（前端自己
分组），排序口径（置顶 / 最近消息）也不变。所以这里需要的不是 is_archived 布尔列，
而是一个时间戳——非空即已归档，顺带记下归档时间。

列类型 TIMESTAMP 且可空：历史会话一律 NULL（= 未归档），不需要回填。

幂等性：先查 information_schema 再决定是否 ALTER，重复执行无副作用。

用法：
    cd backend
    .venv\\Scripts\\python.exe migrations/007_conversation_archive.py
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

TABLE = "conversations"
COLUMN = "archived_at"


async def up() -> bool:
    """加列，返回是否真的新建（已存在返回 False）。"""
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
            logger.info("migration_007_skipped", reason="column_exists")
            return False
        # 可空且无默认值：历史会话自动视为「未归档」
        await session.execute(
            text(f"ALTER TABLE {TABLE} ADD COLUMN {COLUMN} TIMESTAMP")
        )
    logger.info("migration_007_applied")
    return True


async def down() -> None:
    async with get_session() as session:
        await session.execute(
            text(f"ALTER TABLE {TABLE} DROP COLUMN IF EXISTS {COLUMN}")
        )
    logger.info("migration_007_reverted")


async def main() -> None:
    added = await up()
    print(f"{TABLE}.{COLUMN}: {'已新增' if added else '已存在，跳过'}")


if __name__ == "__main__":
    asyncio.run(main())
