"""012_preference_docs：长期偏好从「逐字段表」改为「整份 Markdown + 复盘游标」。

## 做什么

- 建 ``preference_docs``：每人一份 Markdown，``version`` 是乐观锁。
- 建 ``preference_review_state``：每（用户, 笔记本）一条游标，记录复盘喂到哪条消息。
- 删 ``user_preferences``：旧表已无数据，字段模型（output_format / depth …）
  与「整份 Markdown」不是一回事，留着只会让两套语义并存。

## 外键为什么挂在 users.username 上

本仓库的「用户身份」是 JWT 里的 username（varchar）：notebooks / files / messages
的 user_id 全是这个字符串。``users.id`` 是 UUID，与这些列不同型，没法直接做外键。
所以两张新表的 user_id 外键指向 ``users.username``（唯一约束），删号时
ON DELETE CASCADE 连带清掉偏好与游标；notebook_id 指向 ``notebooks.id``。

## 幂等

建表全部 ``IF NOT EXISTS``、删表 ``IF EXISTS``：新库（create_all 已按当前模型
建好）上跑是纯 no-op；旧库跑一次完成切换；重复跑不会报错，也不会多删东西。

用法（先备份，再执行）：

    cd backend
    .venv\\\\Scripts\\\\python.exe migrations/012_preference_docs.py
"""

from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

import structlog
from sqlalchemy import text

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:  # 允许 `python migrations/012_*.py` 直接跑
    sys.path.insert(0, str(BACKEND_ROOT))

from storage.database import get_session  # noqa: E402

logger = structlog.get_logger()

# 建表语句（顺序即依赖顺序：都不依赖对方，保持文档顺序便于对照）
CREATE_STATEMENTS = (
    (
        "preference_docs",
        """
        CREATE TABLE IF NOT EXISTS preference_docs (
            user_id varchar(255) PRIMARY KEY
                REFERENCES users(username) ON DELETE CASCADE,
            content text NOT NULL DEFAULT '',
            version integer NOT NULL DEFAULT 0,
            updated_at timestamptz NOT NULL
        )
        """,
    ),
    (
        "preference_review_state",
        """
        CREATE TABLE IF NOT EXISTS preference_review_state (
            user_id varchar(255) NOT NULL
                REFERENCES users(username) ON DELETE CASCADE,
            notebook_id uuid NOT NULL
                REFERENCES notebooks(id) ON DELETE CASCADE,
            reviewed_through_message_id uuid NOT NULL,
            reviewed_through_created_at timestamptz NOT NULL,
            updated_at timestamptz NOT NULL,
            PRIMARY KEY (user_id, notebook_id)
        )
        """,
    ),
)

# 旧表：迁移 011 之后已无写入方，删掉即完成切换
LEGACY_TABLE = "user_preferences"


@dataclass
class MigrationReport:
    executed: bool
    created: list[str] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)


async def apply(session_factory=get_session) -> MigrationReport:
    """建新表、删旧表；可重复调用。"""
    report = MigrationReport(executed=True)

    async with session_factory() as session:
        for table, statement in CREATE_STATEMENTS:
            existed = (
                await session.execute(
                    text("SELECT to_regclass(:name)"), {"name": table}
                )
            ).scalar()
            await session.execute(text(statement))
            if existed is None:
                report.created.append(table)

        legacy_existed = (
            await session.execute(
                text("SELECT to_regclass(:name)"), {"name": LEGACY_TABLE}
            )
        ).scalar()
        await session.execute(text(f"DROP TABLE IF EXISTS {LEGACY_TABLE}"))
        if legacy_existed is not None:
            report.dropped.append(LEGACY_TABLE)

    logger.info("migration_012_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    print("\n偏好表已就绪；user_preferences 已删除（如曾存在）。")


if __name__ == "__main__":
    main()
