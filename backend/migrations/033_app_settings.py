
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from storage.database import close_db, engine  # noqa: E402

TABLE = "app_settings"

DDL = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
    key VARCHAR(64) PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
)
"""


async def main() -> None:
    async with engine.begin() as conn:
        exists = (
            await conn.execute(
                text(
                    "SELECT count(*) FROM information_schema.tables "
                    "WHERE table_name = :name"
                ),
                {"name": TABLE},
            )
        ).scalar()
        await conn.execute(text(DDL))
        after = (
            await conn.execute(text(f"SELECT count(*) FROM {TABLE}"))
        ).scalar()
    await close_db()
    print(f"{TABLE}: 迁移前存在={bool(exists)}，迁移后行数={after}")


if __name__ == "__main__":
    asyncio.run(main())
