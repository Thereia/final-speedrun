"""002_drop_legacy_tables：删掉旧模型遗留的四张表。

删除范围（ADR-001 第五节「删除」）：

    documents / document_chunks  —— 被 files / chunks 取代
    sessions                     —— 从未写入过（实测 0 行），被 conversations 取代
    conversation_checkpoints     —— LangGraph checkpointer 的表；图已不再挂
                                    checkpointer，对话历史改由 messages 承载

顺序上先删子表再删父表（旧 schema 没有外键，但保持这个习惯）：
document_chunks → documents → sessions → conversation_checkpoints

幂等性：全部走 DROP TABLE IF EXISTS，重复执行只会打印 0 张表；
表不存在时也不会报错，所以 migrations/ 整个目录可以反复重跑。

前置条件：**必须先跑过 001_notebooks.py**（把旧 documents 里有价值的数据搬进
新模型）。本脚本因此会在删除前统计旧表行数并打印出来，方便对照 001 的报告。

用法：
    cd backend
    .venv\\Scripts\\python.exe migrations/002_drop_legacy_tables.py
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
if str(BACKEND_ROOT) not in sys.path:  # 允许 `python migrations/002_drop_legacy_tables.py` 直接跑
    sys.path.insert(0, str(BACKEND_ROOT))

from storage.database import get_session  # noqa: E402

logger = structlog.get_logger()

# 删表顺序即执行顺序；换顺序不影响正确性，只是读日志时更符合"子表在前"的直觉
LEGACY_TABLES = ("document_chunks", "documents", "sessions", "conversation_checkpoints")


@dataclass
class DropReport:
    """删表结果：重复执行时 dropped 应为空、rows_before 全为 0。"""

    rows_before: dict[str, int] = field(default_factory=dict)
    dropped: list[str] = field(default_factory=list)
    already_absent: list[str] = field(default_factory=list)


async def drop_legacy_tables(session_factory=get_session) -> DropReport:
    """删除旧表；表不存在时跳过。可重复调用。"""
    report = DropReport()

    async with session_factory() as session:
        for table in LEGACY_TABLES:
            exists = (
                await session.execute(
                    text("SELECT to_regclass(:name)"), {"name": table}
                )
            ).scalar()

            if exists is None:
                report.already_absent.append(table)
                report.rows_before[table] = 0
                continue

            # 删之前记一下行数：这是「旧数据已经被 001 搬走」的唯一事后凭证
            report.rows_before[table] = (
                await session.execute(text(f"SELECT COUNT(*) FROM {table}"))
            ).scalar_one()
            await session.execute(text(f"DROP TABLE {table}"))
            report.dropped.append(table)

    logger.info("migration_002_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(drop_legacy_tables())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
