"""006_conversation_pin：给 conversations 加 is_pinned 列。

会话列表原先只能按最近消息排序，常用的会话会被新会话越挤越靠下。置顶是会话管理
里成本最低、收益最直接的一项（重命名 / 删除 / 置顶，见 ROADMAP 批次三的功能缺口）。

列类型 BOOLEAN NOT NULL DEFAULT FALSE：历史数据自动视为「未置顶」，不需要回填。

幂等性：先查 information_schema 再决定是否 ALTER，重复执行无副作用。

用法：
    cd backend
    .venv\\Scripts\\python.exe migrations/006_conversation_pin.py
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
COLUMN = "is_pinned"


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
            logger.info("migration_006_skipped", reason="column_exists")
            return False
        # DEFAULT false：历史会话一律未置顶，列表顺序与升级前一致
        await session.execute(
            text(f"ALTER TABLE {TABLE} ADD COLUMN {COLUMN} BOOLEAN NOT NULL DEFAULT false")
        )
    logger.info("migration_006_applied")
    return True


async def down() -> None:
    async with get_session() as session:
        await session.execute(
            text(f"ALTER TABLE {TABLE} DROP COLUMN IF EXISTS {COLUMN}")
        )
    logger.info("migration_006_reverted")


async def main() -> None:
    added = await up()
    print(f"{TABLE}.{COLUMN}: {'已新增' if added else '已存在，跳过'}")


if __name__ == "__main__":
    asyncio.run(main())
