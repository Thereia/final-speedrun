"""009_generation_runs_step_count：给 generation_runs 加 step_count 列。

ADR-002 §二.6 要求运行记录保存「状态、错误码、首字耗时、总耗时、**步数**、帧数」。
migration 008 建表时按 docs/agent-plan-v1.md §1.2 的 DDL 走，漏了步数；工具循环落地
后「一轮走了几步」是判断首字变慢原因的关键（生成 1 步 vs 生成 + 两次工具往返），
所以单独补一列，而不是改 ADR 把这项删掉。

默认 1：当前一轮只有一次生成，历史行与工具循环之前的行都是 1 步。

幂等性：先查 information_schema.columns 再决定是否 ALTER，重复执行无副作用。

用法：
    cd backend
    .venv\\Scripts\\python.exe migrations/009_generation_runs_step_count.py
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

TABLE = "generation_runs"
COLUMN = "step_count"


async def up() -> bool:
    """加列，返回是否真的新增（已存在返回 False）。"""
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
            logger.info("migration_009_skipped", reason="column_exists")
            return False
        await session.execute(
            text(f"ALTER TABLE {TABLE} ADD COLUMN {COLUMN} INTEGER NOT NULL DEFAULT 1")
        )
    logger.info("migration_009_applied")
    return True


async def down() -> None:
    async with get_session() as session:
        await session.execute(
            text(f"ALTER TABLE {TABLE} DROP COLUMN IF EXISTS {COLUMN}")
        )
    logger.info("migration_009_reverted")


async def main() -> None:
    added = await up()
    print(f"{TABLE}.{COLUMN}: {'已新增' if added else '已存在，跳过'}")


if __name__ == "__main__":
    asyncio.run(main())
