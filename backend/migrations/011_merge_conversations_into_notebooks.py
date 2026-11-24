"""011_merge_conversations_into_notebooks：把「笔记本 + 会话」合并成一个对象。

## 破坏性，先备份

本迁移**删掉全部领域表**，只保留 ``users`` / ``user_preferences``。表结构与新模型
（storage/models.py）不一致的列也一并重置，所以没有逐列 ALTER 的兼容路径——这是
有意的：``notebooks`` 与 ``conversations`` 两表并存的兼容期会立刻长出双 id 传参。

执行前必须先备份（生产库同理；本仓库的开发库是 PostgreSQL，用 pg_dump）：

    pg_dump -h <host> -U <user> -Fc <dbname> > backup_before_011.dump

恢复：

    pg_restore -h <host> -U <user> -d <dbname> --clean backup_before_011.dump

## 删什么

领域表（按依赖顺序，子表在前）：

    messages → generation_runs → notebook_files → chunks → files
    → conversations → notebooks

保留：``users`` / ``user_preferences``（账号与偏好，与本次合并无关）。

删完之后由**重启后的 create_all**按新模型重建（``storage/database.py:init_db``）：

- ``notebooks`` 多出 ``is_pinned`` / ``archived_at`` / ``last_message_at``；
- ``messages.notebook_id`` 取代 ``messages.conversation_id``（外键 → notebooks，CASCADE）；
- ``generation_runs.notebook_id`` 取代 ``conversation_id``，**这次补上外键**
  （旧表刻意无外键，删会话后残留的 run 行清不掉——那是已知 bug）；
- ``conversations`` 表消失。

## 幂等 / 可重复

全部走 ``DROP TABLE IF EXISTS``：表不存在时不报错。重复执行等于「再重置一次」，
数据已空，因此没有副作用；跑到一半失败也能重跑（缺哪张补哪张）。

## 顺序为什么不能换

messages / generation_runs 挂在 notebooks 下，notebook_files 同时挂 notebooks 与
files，chunks 挂 files。先删子表再删父表，就不会撞外键约束；顺序反过来必须靠
``CASCADE``，而 ``CASCADE`` 会连带删掉依赖它的表——静默多删一张表比报错更糟。

用法（**不要在正式库上跑**）：

    cd backend
    .venv\\Scripts\\python.exe migrations/011_merge_conversations_into_notebooks.py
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
if str(BACKEND_ROOT) not in sys.path:  # 允许 `python migrations/011_*.py` 直接跑
    sys.path.insert(0, str(BACKEND_ROOT))

from storage.database import get_session  # noqa: E402

logger = structlog.get_logger()

# 删除顺序即执行顺序：子表在前，父表在后（见模块 docstring「顺序为什么不能换」）
DOMAIN_TABLES = (
    "messages",
    "generation_runs",
    "notebook_files",
    "chunks",
    "files",
    "conversations",
    "notebooks",
)

# 重建后必须仍然存在的表：删表前记录下来，迁移结束后对照打印
KEPT_TABLES = ("users", "user_preferences")


@dataclass
class MergeReport:
    """删表结果：dropped 为空表示所有领域表本来就不存在（重跑）。"""

    rows_before: dict[str, int] = field(default_factory=dict)
    dropped: list[str] = field(default_factory=list)
    already_absent: list[str] = field(default_factory=list)
    kept_after: list[str] = field(default_factory=list)


async def drop_domain_tables(session_factory=get_session) -> MergeReport:
    """删掉领域表；表不存在时跳过。可重复调用。"""
    report = MergeReport()

    async with session_factory() as session:
        for table in DOMAIN_TABLES:
            exists = (
                await session.execute(
                    text("SELECT to_regclass(:name)"), {"name": table}
                )
            ).scalar()

            if exists is None:
                report.already_absent.append(table)
                report.rows_before[table] = 0
                continue

            # 删之前记行数：这是「破坏性」的唯一事后凭证（备份文件里才是真数据）
            report.rows_before[table] = (
                await session.execute(text(f"SELECT COUNT(*) FROM {table}"))
            ).scalar_one()
            await session.execute(text(f"DROP TABLE {table}"))
            report.dropped.append(table)

        for table in KEPT_TABLES:
            exists = (
                await session.execute(
                    text("SELECT to_regclass(:name)"), {"name": table}
                )
            ).scalar()
            if exists is not None:
                report.kept_after.append(table)

    logger.info("migration_011_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(drop_domain_tables())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    if report.dropped:
        print(
            "\n领域表已删除。重启后端（init_db 的 create_all）按新模型重建；"
            "重建后 notebooks / messages / generation_runs 都是空表。"
        )
    else:
        print("\n领域表本来就不存在，无需重建。")


if __name__ == "__main__":
    main()
