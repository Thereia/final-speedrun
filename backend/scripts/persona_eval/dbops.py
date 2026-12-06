"""直连共享库与 Redis 的小工具：读写偏好文档、清缓存。

只在实验脚本里用；服务端代码不调它。
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import asyncpg

ENV = Path(__file__).resolve().parents[2] / ".env"
PREFS_KEY = "prefs:doc:{user_id}"


def _env(key: str) -> str:
    for line in ENV.read_text(encoding="utf-8").splitlines():
        if line.startswith(key + "="):
            return line.split("=", 1)[1].strip()
    raise KeyError(key)


def _pg_url() -> str:
    return re.sub(r"^postgresql\+asyncpg://", "postgresql://", _env("DATABASE_URL"))


def _redis_url() -> str:
    return _env("REDIS_URL")


async def _conn():
    return await asyncpg.connect(_pg_url(), timeout=15)


async def read_doc(user_id: str) -> tuple[str, int]:
    c = await _conn()
    try:
        row = await c.fetchrow(
            "SELECT content, version FROM preference_docs WHERE user_id=$1", user_id
        )
        return (row["content"], row["version"]) if row else ("", -1)
    finally:
        await c.close()


async def write_doc(user_id: str, content: str) -> None:
    """整份覆盖并把 version +1（乐观锁语义与服务端一致）。"""
    c = await _conn()
    try:
        await c.execute(
            """
            INSERT INTO preference_docs (user_id, content, version, updated_at)
            VALUES ($1, $2, 1, now())
            ON CONFLICT (user_id) DO UPDATE
               SET content = EXCLUDED.content,
                   version = preference_docs.version + 1,
                   updated_at = now()
            """,
            user_id,
            content,
        )
    finally:
        await c.close()


async def reset_doc(user_id: str) -> None:
    """回到「从没复盘过」：删行 + 删游标。"""
    c = await _conn()
    try:
        await c.execute("DELETE FROM preference_docs WHERE user_id=$1", user_id)
        await c.execute(
            "DELETE FROM preference_review_state WHERE user_id=$1", user_id
        )
    finally:
        await c.close()


async def cursor_rows(user_id: str) -> list[dict]:
    c = await _conn()
    try:
        rows = await c.fetch(
            "SELECT notebook_id, reviewed_through_message_id, reviewed_through_created_at "
            "FROM preference_review_state WHERE user_id=$1",
            user_id,
        )
        return [dict(r) for r in rows]
    finally:
        await c.close()


def drop_cache(user_id: str) -> None:
    import redis as redis_lib

    r = redis_lib.Redis.from_url(_redis_url(), socket_timeout=10)
    r.delete(PREFS_KEY.format(user_id=user_id))
    r.close()


async def _amain() -> None:
    import sys

    user = sys.argv[1] if len(sys.argv) > 1 else ""
    if user:
        print("doc:", await read_doc(user))
        print("cursor:", await cursor_rows(user))


if __name__ == "__main__":
    asyncio.run(_amain())
