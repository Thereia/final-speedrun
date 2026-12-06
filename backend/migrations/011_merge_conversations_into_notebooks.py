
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

DOMAIN_TABLES = (
    "messages",
    "generation_runs",
    "notebook_files",
    "chunks",
    "files",
    "conversations",
    "notebooks",
)

KEPT_TABLES = ("users", "user_preferences")


@dataclass
class MergeReport:

    rows_before: dict[str, int] = field(default_factory=dict)
    dropped: list[str] = field(default_factory=list)
    already_absent: list[str] = field(default_factory=list)
    kept_after: list[str] = field(default_factory=list)


async def drop_domain_tables(session_factory=get_session) -> MergeReport:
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
