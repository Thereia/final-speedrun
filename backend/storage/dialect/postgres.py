"""PostgreSQL 的 SQL 写法。与 ``sqlite.py`` 同名函数一一对应。

为什么拆成两个文件而不是一个函数里两个分支
------------------------------------------
拼一条 SQL 要调用五六个片段。写成「一个函数里一个 if」时，每次拼语句都要走一遍
判断，两种写法也混在同一个函数体里。拆开之后，``storage/dialect/__init__.py`` 在
**导入时**选一份，运行期一个判断都没有；两种写法各自成文，改哪边一目了然。

代价也写在这里：两个文件必须同名同签名，改一处要记得另一处。护栏是
``tests/test_dialect_fragments.py``：两份实现都要被真执行一遍（SQLite 那份用标准库
``sqlite3`` 跑真语句），漏改一边当场红。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Sequence

# kind -> PostgreSQL 类型名
_CAST_TYPES = {
    "text": "text",
    "int": "int",
    "uuid": "uuid",
    "bool": "boolean",
    "json": "jsonb",
    "ts": "timestamptz",
    "numeric": "numeric",
}


def sql_now() -> str:
    """当前时间。"""
    return "now()"


def interval_after(base: str, seconds_param: str) -> str:
    """``base`` 之后 ``seconds_param`` 秒。``seconds_param`` 是参数名（含冒号）。"""
    return f"{base} + make_interval(secs => {seconds_param})"


def sql_now_minus_interval(seconds_param: str) -> str:
    """``当前时间 - seconds_param 秒``。"""
    return f"now() - make_interval(secs => {seconds_param})"


def sql_now_minus(seconds: int) -> str:
    """``当前时间 - 固定秒数``（字面量，不是参数）。"""
    return f"now() - interval '{int(seconds)} second'"


def never() -> str:
    """「比任何真实时间都早」的哨兵。"""
    return "'-infinity'::timestamptz"


def any_list(column: str, param: str, cast: str | None = None) -> str:
    """``column`` 命中参数里的任一值；``cast='uuid'`` 时显式转数组类型。"""
    if cast:
        return f"{column} = ANY(CAST({param} AS {cast}[]))"
    return f"{column} = ANY({param})"


def any_param(values: Sequence[Any]) -> Any:
    """``any_list`` 的配套参数：驱动要 Python list。"""
    return list(values)


def uuid_param(value: uuid.UUID | str) -> uuid.UUID:
    """单个 UUID 参数：驱动要 uuid 对象。"""
    if isinstance(value, str):
        return uuid.UUID(value)
    return value


def dt_param(value: datetime) -> datetime:
    """时间参数：带时区，asyncpg 才不会按本地时间解释。"""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def for_update_skip_locked() -> str:
    """从一堆候选里挑一行时跳过别人锁住的行。"""
    return "FOR UPDATE SKIP LOCKED"


def epoch_seconds(column: str) -> str:
    """时间列转 Unix 秒。"""
    return f"EXTRACT(EPOCH FROM {column})"


def ilike(column: str, param: str) -> str:
    """大小写不敏感匹配。"""
    return f"{column} ILIKE {param}"


def greatest(left: str, right: str) -> str:
    """两个值的较大者。"""
    return f"GREATEST({left}, {right})"


def cast(expr: str, kind: str) -> str:
    """显式类型强转（asyncpg 推断不出 NULL 参数的类型）。"""
    return f"CAST({expr} AS {_CAST_TYPES[kind]})"


def trim_chars() -> str:
    """``str.strip()`` 去掉的那套 ASCII 空白（``E''`` 转义串）。"""
    return "E' \\t\\n\\r\\f\\v'"


def has_text(column: str) -> str:
    """去掉首尾空白后仍有内容。"""
    return f"trim({column}, {trim_chars()}) <> ''"


def json_array_contains(column: str, value: str) -> str:
    """JSON 数组里有没有这个标量（布尔谓词）。"""
    return (
        f"EXISTS (SELECT 1 FROM jsonb_array_elements_text({column}) v"
        f" WHERE v = {value})"
    )


def json_array_append(column: str, value: str) -> str:
    """把标量追加到 JSON 数组末尾。"""
    return f"{column} || jsonb_build_array({value})"


def advisory_xact_lock(param: str = ":key") -> str:
    """按 ``param`` 取事务级锁（提交/回滚自动释放）。"""
    return f"SELECT pg_advisory_xact_lock(hashtext({param}))"


def pick_one_per(source: str, columns: str, partition_by: str, order_by: str) -> str:
    """每个 ``partition_by`` 组合只留一行（由 ``order_by`` 决定留哪行）。"""
    return (
        f"SELECT DISTINCT ON ({partition_by}) {columns} FROM {source}"
        f" ORDER BY {partition_by}, {order_by}"
    )
