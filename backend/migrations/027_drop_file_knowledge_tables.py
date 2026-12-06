
from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

import structlog
from sqlalchemy import text

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from storage.database import get_session  # noqa: E402

logger = structlog.get_logger()

DROPPED_TABLES = ("file_knowledge_points", "file_knowledge_extractions")


@dataclass
class MigrationReport:
    executed: bool
    dropped: list[str] = field(default_factory=list)
    rows: dict[str, int] = field(default_factory=dict)


async def _table_exists(session, table: str) -> bool:
    return (
        await session.execute(
            text("SELECT to_regclass(:table)"),
            {"table": f"public.{table}"},
        )
    ).scalar() is not None


async def apply(session_factory=get_session) -> MigrationReport:
    report = MigrationReport(executed=True)

    async with session_factory() as session:
        if not await _table_exists(session, "notebook_knowledge_points"):
            raise RuntimeError(
                "notebook_knowledge_points 不存在：请先跑 026_notebook_knowledge_points.py"
            )

        for table in DROPPED_TABLES:
            if not await _table_exists(session, table):
                continue
            report.rows[table] = int(
                (await session.execute(text(f"SELECT count(*) FROM {table}"))).scalar()
                or 0
            )
            await session.execute(text(f"DROP TABLE IF EXISTS {table}"))
            report.dropped.append(table)

        await session.commit()

    logger.info("migration_027_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    if not report.dropped:
        print("\n两张旧表都不存在：本脚本没什么可删的（新库或已经删过）。")
        return
    print(
        "\n文件级旧表已删除："
        + " / ".join(report.dropped)
        + "\n此后回滚到 Q2 的代码会 500。删前导出的两份 JSON 在 backend/.backups/027/。"
    )


if __name__ == "__main__":
    main()
