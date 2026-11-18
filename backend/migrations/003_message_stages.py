"""003_message_stages：给 messages 加 stages 列。

「本轮流程」原先只在前端流式过程中累积（`onStage` 写进消息对象），历史会话
从数据库重建消息时没有这一列，流程框就消失了——用户实测到「原本有思考过程，
点一下左侧会话就没了」。

列类型 JSONB：存阶段中文文案的数组，按到达顺序。只对 assistant 行有意义，
user 行留 NULL。

幂等性：先查 information_schema 再决定是否 ALTER，重复执行无副作用。

用法：
    cd backend
    .venv\\Scripts\\python.exe migrations/003_message_stages.py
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

COLUMN = "stages"


async def up() -> bool:
    """加列，返回是否真的新建（已存在返回 False）。"""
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
