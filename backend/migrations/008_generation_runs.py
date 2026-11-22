"""008_generation_runs：给 messages 加终态列，并新建 generation_runs 表。

ADR-002 §二.3 把「落库时机」定成：回答先落一条「生成中」记录、每步结束刷新，
收尾改成三个终态之一（完成 / 失败 / 已中断）；组装下一轮上下文时**过滤掉**非
完成态的半截回答，否则模型会照着自己的半截话继续写。本切片只落数据结构与读
路径（写入行为——失败写库、重试、中断扫描——留给下一个切片），所以这里不做
任何数据回填，只加列与建表。

一个迁移两件事（docs/agent-plan-v1.md §1.2 明确要求）：

1. ``messages.status`` ``varchar(16) NOT NULL DEFAULT 'ok'``
   ok / failed / interrupted —— 历史行都是「整轮一次写入」的完成态，靠 DEFAULT
   就地变 'ok'，不需要 UPDATE 回填；
2. ``messages.error_code`` ``varchar(32)`` 可空 —— 只有非 ok 的行才有值
   （upstream_5xx / timeout_chunk / timeout_total …，口径见 §1.5）；
3. ``generation_runs``：一次生成一行，**只写终态**（completed / failed），从不
   预写 running。没有 running 行就没有「重启后永远活着的假行」，因此不需要心跳、
   不需要 60s 扫描器、不需要启动恢复（§1.3 与 ADR-002 §二.6 的裁决）。它要回答
   的只有三个数：失败率、首字 P50/P90、attempts 分布。

不一致项：ADR-002 §二.3 说回答先落一条「生成中」记录，而 v1 的列取值只
允许终态（ok / failed / interrupted，见 §1.2、§1.3 的「持久化状态只有 3 个」）。
本迁移按 v1 执行；即便以后真加 'generating'，读路径的过滤口径（只喂 'ok'）
也已覆盖它，不需要改这里。

时间口径：``created_at`` 是 ``TIMESTAMP``（naive）且 ``DEFAULT now()``。裸 ``now()``
是 timestamptz，存进 timestamp 列会按服务器 TimeZone 换算（本机 +08 差 8 小时），
与 ``messages.created_at``（Python ``utcnow``）不是同一把尺子；写入方应显式传
UTC 的 naive 时间（同 services/chat_service.py 的 write_turn），DEFAULT 只是兜底。

幂等性：两列各自查 ``information_schema.columns``，表查
``information_schema.tables``；重复执行既不报错也不重建，``up()`` 返回 False。
每一步分开判断还带来一个好处：如果上次跑到一半失败（例如列建好、建表失败），
重跑会从缺的那一步接着做，不会重复建已有的东西。

用法：
    cd backend
    .venv\\\\Scripts\\\\python.exe migrations/008_generation_runs.py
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

MESSAGES_TABLE = "messages"
RUNS_TABLE = "generation_runs"

# 列名 → 列定义。字典保持插入顺序，也就是执行顺序；两列互不依赖。
# DEFAULT 'ok' 让已有的每条消息就地成为「完成态」——旧数据全是整轮一次性写入的。
MESSAGE_COLUMNS: dict[str, str] = {
    "status": "VARCHAR(16) NOT NULL DEFAULT 'ok'",
    "error_code": "VARCHAR(32)",
}

# 与 storage/models.py 的 GenerationRun 必须逐列对齐：建库有两条路
# （新库走 Base.metadata.create_all，老库走这个迁移），形状不一致只会在
# 某一台机器上暴露。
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
    """列是否存在（information_schema 是权威口径，不看 DDL 文本）。"""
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
    """建两列 + 建表，返回是否真的改动了什么（三样都已存在时返回 False）。"""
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
    """回滚：删表再删列（与 up 相反的顺序；IF EXISTS 让重复回滚也无副作用）。"""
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
