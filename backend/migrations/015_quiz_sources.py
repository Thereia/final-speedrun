"""015_quiz_sources：给两张题库表记下「这道题是从哪几段材料出的」。

出题服务已经能接受材料片段（见 services/quiz_generation_service.py 的 evidence
参数），存题时把出处一起留下，两列按下标一一对应：

- source_chunk_ids：每段材料的来源标识（检索结果给到文件粒度，所以现在是 file_id）
- source_pages：对应片段的页码（DOCX 这类没有页概念的文档如实存 null）

两列可空、无默认值：凭常识出的题与历史数据都没有出处，可空才表达得出「不知道」，
写空数组会让人以为「查过，一段都没有」。旧代码读到多出来的可空列不受影响。

用法：

    cd backend
    .venv\\Scripts\\python.exe migrations/015_quiz_sources.py
"""

from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

import structlog
from sqlalchemy import text

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from storage.database import get_session  # noqa: E402

logger = structlog.get_logger()

# 两张表都要补：题目落在哪张表取决于考察来源，出处的形状完全一样。
TABLES = ("material_quiz", "past_exam_quiz")

COLUMNS = ("source_chunk_ids", "source_pages")

ADD_COLUMN_SQL = "ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} jsonb"


@dataclass
class MigrationReport:
    executed: bool
    columns: list[str]


async def apply(session_factory=get_session) -> MigrationReport:
    """加列（ADD COLUMN IF NOT EXISTS，可重复执行）。"""
    added: list[str] = []
    async with session_factory() as session:
        for table in TABLES:
            for column in COLUMNS:
                await session.execute(
                    text(ADD_COLUMN_SQL.format(table=table, column=column))
                )
                added.append(f"{table}.{column}")
        await session.commit()

    report = MigrationReport(executed=True, columns=added)
    logger.info("migration_015_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    print("\n题目出处两列已就绪（material_quiz / past_exam_quiz）。")


if __name__ == "__main__":
    main()
