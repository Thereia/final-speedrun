"""SQL 方言片段：唯一知道 PostgreSQL 与 SQLite 写法差别的地方。

为什么有这个模块
----------------
仓库要支持两种启动形态（本地 SQLite / 线上 PostgreSQL），而两边的写法在
几处**必然不同**：当前时间、时间加减、数组参数、无穷小哨兵、行锁、类型强转。
把这些差别收在一个模块里，仓库层的每条 SQL 只写一遍，换方言时改这里，
不用回到 20 个文件里逐条找 ``now()``。

约定
----
1. 片段函数返回**一段 SQL 文本**，拼进 f-string；参数名带冒号（如 ``':lease_seconds'``）
   由调用方原样传进来，本模块不绑定参数值。
2. 参数值的方言差异（数组在 PG 是 list、在 SQLite 是 JSON 文本）走 ``any_param``，
   与 ``any_list`` 配对使用。
3. 业务代码不 import 本模块；只有 ``storage/`` 下的仓库可以。这条由
   ``tests/test_storage_sql_structure.py`` 守着。

SQLite 侧的取舍
---------------
- 时间列按 SQLAlchemy 的默认行为存 ISO 文本，比较按字典序，与 PG 的 timestamptz
  语义在「同一时钟、同一格式」下等价；``datetime()`` 会丢掉微秒，租约判据只需要
  秒级精度，这是有意的。
- 没有行锁，``for_update_skip_locked()`` 返回空串。SQLite 单写者，认领仍靠
  ``UPDATE ... WHERE ... RETURNING`` 的原子性，不靠行锁。
"""

from __future__ import annotations

import json
from functools import lru_cache
from typing import Any, Sequence

POSTGRES = "postgresql"
SQLITE = "sqlite"

# kind -> (PostgreSQL 类型名, SQLite 类型名)
_CAST_TYPES = {
    "text": ("text", "TEXT"),
    "int": ("int", "INTEGER"),
    "uuid": ("uuid", "TEXT"),
    "bool": ("boolean", "INTEGER"),
    "json": ("jsonb", "TEXT"),
    "ts": ("timestamptz", "TEXT"),
    # ``numeric`` 只服务于「取整之前那一次除法」：PG 侧 ``::numeric`` 让整数相除不走
    # 整数除法（5/2 = 2.5 而不是 2），SQLite 侧只有 REAL 能表达同一件事——写成
    # ``NUMERIC`` 的话亲和性会把两个整数留在整数域，除法又变回截断，那是另一个结果。
    "numeric": ("numeric", "REAL"),
}


@lru_cache(maxsize=1)
def current_dialect() -> str:
    """当前进程连的是哪种库。只读一次配置，之后走缓存。

    延迟 import config：本模块会被仓库层在导入期引用，而单测里不该为了拿一个
    片段就去读 .env。
    """
    from config import get_settings

    url = get_settings().database_url
    return SQLITE if url.startswith("sqlite") else POSTGRES


def _resolve(dialect: str | None) -> str:
    return dialect or current_dialect()


def sql_now(dialect: str | None = None) -> str:
    """当前时间。"""
    if _resolve(dialect) == SQLITE:
        # 带毫秒，与 SQLAlchemy 写进去的 ISO 文本格式对齐
        return "strftime('%Y-%m-%d %H:%M:%f', 'now')"
    return "now()"


def interval_after(base: str, seconds_param: str, dialect: str | None = None) -> str:
    """``base`` 之后 ``seconds_param`` 秒。

    ``seconds_param`` 是 SQL 参数名（含冒号），如 ``':lease_seconds'``。
    """
    if _resolve(dialect) == SQLITE:
        return f"datetime({base}, '+' || {seconds_param} || ' seconds')"
    return f"{base} + make_interval(secs => {seconds_param})"


def sql_now_minus_interval(seconds_param: str, dialect: str | None = None) -> str:
    """``当前时间 - seconds_param 秒``，用于「早于这一刻 = 滞留」这类判据。"""
    if _resolve(dialect) == SQLITE:
        return f"datetime('now', '-' || {seconds_param} || ' seconds')"
    return f"now() - make_interval(secs => {seconds_param})"


def never(dialect: str | None = None) -> str:
    """「比任何真实时间都早」的哨兵，用于 COALESCE 的可空时间列。"""
    if _resolve(dialect) == SQLITE:
        return "'0001-01-01 00:00:00'"
    return "'-infinity'::timestamptz"


def any_list(column: str, param: str, cast: str | None = None, dialect: str | None = None) -> str:
    """``column`` 命中参数里的任一值。与 ``any_param`` 配对使用。

    ``cast='uuid'`` 时 PG 侧显式转数组类型（asyncpg 推断不出来）。
    """
    if _resolve(dialect) == SQLITE:
        return f"{column} IN (SELECT value FROM json_each({param}))"
    if cast:
        return f"{column} = ANY(CAST({param} AS {cast}[]))"
    return f"{column} = ANY({param})"


def any_param(values: Sequence[Any], dialect: str | None = None) -> Any:
    """``any_list`` 的配套参数值：PG 要 list，SQLite 要 JSON 文本。"""
    if _resolve(dialect) == SQLITE:
        return json.dumps([str(v) for v in values])
    return list(values)


def for_update_skip_locked(dialect: str | None = None) -> str:
    """行锁。SQLite 没有，返回空串（单写者，认领仍靠 UPDATE 的原子性）。"""
    if _resolve(dialect) == SQLITE:
        return ""
    return "FOR UPDATE SKIP LOCKED"


def epoch_seconds(column: str, dialect: str | None = None) -> str:
    """把时间列转成 Unix 秒，用于算「还剩多久」。"""
    if _resolve(dialect) == SQLITE:
        return f"strftime('%s', {column})"
    return f"EXTRACT(EPOCH FROM {column})"


def ilike(column: str, param: str, dialect: str | None = None) -> str:
    """大小写不敏感匹配。"""
    if _resolve(dialect) == SQLITE:
        return f"LOWER({column}) LIKE LOWER({param})"
    return f"{column} ILIKE {param}"


def cast(expr: str, kind: str, dialect: str | None = None) -> str:
    """显式类型强转。

    asyncpg 推断不出 NULL 参数的类型，PG 侧必须写；SQLite 侧同样写 CAST，
    只是类型名换成本地可用的（UUID 在 SQLite 里没有，落 TEXT）。
    """
    pg_type, sqlite_type = _CAST_TYPES[kind]
    if _resolve(dialect) == SQLITE:
        return f"CAST({expr} AS {sqlite_type})"
    return f"CAST({expr} AS {pg_type})"
