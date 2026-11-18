"""005_message_tools：给 messages 加 selected_tools 列。

本轮选中的工具原先只出现在 SSE 的 done 帧里，历史会话回看时工具列表就丢了——
`messages` 只存了 stages，没有 selected_tools。点开左侧历史会话，界面上的
「本轮流程」能看到阶段，却看不到当时选了哪些工具。

列类型 JSONB：存工具名数组（如 ["knowledge_explainer", "quiz_generator"]）。
只对 assistant 行有意义，user 行留 NULL。

幂等性：先查 information_schema 再决定是否 ALTER，重复执行无副作用。

用法：
    cd backend
    .venv\\Scripts\\python.exe migrations/005_message_tools.py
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

TABLE = "messages"
COLUMN = "selected_tools"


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
            logger.info("migration_005_skipped", reason="column_exists")
            return False
        await session.execute(text(f"ALTER TABLE {TABLE} ADD COLUMN {COLUMN} JSONB"))
    logger.info("migration_005_applied")
    return True


async def down() -> None:
    async with get_session() as session:
        await session.execute(
            text(f"ALTER TABLE {TABLE} DROP COLUMN IF EXISTS {COLUMN}")
        )
    logger.info("migration_005_reverted")


async def main() -> None:
    added = await up()
    print(f"{TABLE}.{COLUMN}: {'已新增' if added else '已存在，跳过'}")


if __name__ == "__main__":
    asyncio.run(main())
