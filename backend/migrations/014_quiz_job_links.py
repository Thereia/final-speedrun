"""014_quiz_job_links：给 quiz_generation_job 加 quiz_ids，记下这个任务产出了哪些题。

## 为什么单独一列

生成任务是「一次请求生成 N 道题」，但生成的题目落在 material_quiz / past_exam_quiz
两张表里，没有指回 job 的外键（题也可能来自别处）。进度查询要回答「这个任务出了哪几道」，
就必须在被追踪的 job 上记一份 id 列表；列表本身是数组而不是关系，一列 JSONB 就够，
省掉第 5 张表。

## 幂等性

ADD COLUMN IF NOT EXISTS + 带默认值，可重复执行；已有行补成空数组，
所以 worker 读 `quiz_ids` 不需要再判 NULL。

用法：

    cd backend
    .venv\\Scripts\\python.exe migrations/014_quiz_job_links.py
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

# 默认值用 '[]'::jsonb 写成常量：不带 ::jsonb 时 PG 也能推断，
# 但显式写出来，读 DDL 的人不用猜默认值到底存的是数组还是字符串。
ALTER_STATEMENTS = (
    """
    ALTER TABLE quiz_generation_job
    ADD COLUMN IF NOT EXISTS quiz_ids jsonb NOT NULL DEFAULT '[]'::jsonb
    """,
)


@dataclass
class MigrationReport:
    executed: bool
    columns: list[str]


async def apply(session_factory=get_session) -> MigrationReport:
    """加列；可重复调用。"""
    async with session_factory() as session:
        for statement in ALTER_STATEMENTS:
            await session.execute(text(statement))
        await session.commit()

    report = MigrationReport(executed=True, columns=["quiz_ids"])
    logger.info("migration_014_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    print("\nquiz_generation_job.quiz_ids 已就绪。")


if __name__ == "__main__":
    main()
