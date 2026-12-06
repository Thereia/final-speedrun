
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

LEGACY_TABLE = "user_preferences"


@dataclass
class MigrationReport:
    executed: bool
    created: list[str] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)


async def apply(session_factory=get_session) -> MigrationReport:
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
