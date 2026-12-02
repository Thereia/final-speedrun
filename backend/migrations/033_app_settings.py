"""``app_settings``：运行时可改的模型配置（047 之外的第一个纯键值表）。

为什么单独一张表而不是塞进 .env：`.env` 是仓库外的本地文件，让程序去改写它等于
动一个不该它管的东西，容器里还可能只读。表跟着数据走，SQLite 与 PostgreSQL 同一
条路径。

幂等键是主键 `key`，重复执行只覆盖不新增，安全。
"""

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
