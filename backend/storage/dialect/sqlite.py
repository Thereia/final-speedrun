"""SQLite 的 SQL 写法。与 ``postgres.py`` 同名函数一一对应。

几条只在这里成立的取舍：
- 时间列按 SQLAlchemy 的默认行为存文本，比较按字典序；``datetime()`` 会丢微秒，
  租约只需要秒级，这是有意的。
- 没有行锁：``for_update_skip_locked()`` 返回空串，认领仍靠 ``UPDATE … RETURNING``
  的原子性（单写者）。
- 没有 advisory lock：返回一条空转语句，调用方照旧传参数。
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Sequence

# kind -> SQLite 类型名（UUID 没有原生类型，落 TEXT；布尔落 INTEGER）
_CAST_TYPES = {
    "text": "TEXT",
    "int": "INTEGER",
    "uuid": "TEXT",
    "bool": "INTEGER",
    "json": "TEXT",
    "ts": "TEXT",
    # 取整前要保留小数：SQLite 的 NUMERIC 亲和性会把两个整数留在整数域，
    # 除法又退回截断；REAL 才是「这一步别丢精度」的意思。
    "numeric": "REAL",
}


def sql_now() -> str:
    """当前时间（带毫秒，与 SQLAlchemy 写进去的文本格式对齐）。"""
    return "strftime('%Y-%m-%d %H:%M:%f', 'now')"


def interval_after(base: str, seconds_param: str) -> str:
    """``base`` 之后 ``seconds_param`` 秒。"""
    return f"datetime({base}, '+' || {seconds_param} || ' seconds')"


def sql_now_minus_interval(seconds_param: str) -> str:
    """``当前时间 - seconds_param 秒``。"""
    return f"datetime('now', '-' || {seconds_param} || ' seconds')"


def sql_now_minus(seconds: int) -> str:
    """``当前时间 - 固定秒数``（字面量）。"""
    return f"datetime('now', '-{int(seconds)} seconds')"


def never() -> str:
    """「比任何真实时间都早」的哨兵（SQLite 没有 -infinity）。"""
    return "'0001-01-01 00:00:00'"


def any_list(column: str, param: str, cast: str | None = None) -> str:
    """``column`` 命中参数里的任一值：参数是 JSON 数组，用 ``json_each`` 展开。"""
    return f"{column} IN (SELECT value FROM json_each({param}))"


def any_param(values: Sequence[Any]) -> Any:
    """``any_list`` 的配套参数：JSON 文本，UUID 统一成 32 位十六进制。"""
    return json.dumps([_scalar(v) for v in values])


def _scalar(value: Any) -> Any:
    if isinstance(value, uuid.UUID):
        return value.hex
    if isinstance(value, str):
        try:
            return uuid.UUID(value).hex
        except ValueError:
            return value
    return value


def uuid_param(value: uuid.UUID | str) -> str:
    """单个 UUID 参数：列里存的是 32 位十六进制，带横线会静默匹配 0 行。"""
    if isinstance(value, str):
        value = uuid.UUID(value)
    return value.hex


def dt_param(value: datetime) -> datetime:
    """时间参数：剥掉时区，按 UTC 文本比较。"""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def for_update_skip_locked() -> str:
    """SQLite 没有行锁，返回空串（单写者，认领靠 UPDATE 的原子性）。"""
    return ""


def epoch_seconds(column: str) -> str:
    """时间列转 Unix 秒。"""
    return f"strftime('%s', {column})"


def ilike(column: str, param: str) -> str:
    """大小写不敏感匹配（SQLite 没有 ILIKE）。"""
    return f"LOWER({column}) LIKE LOWER({param})"


def greatest(left: str, right: str) -> str:
    """两个值的较大者（SQLite 没有 GREATEST，标量 MAX 等价）。"""
    return f"MAX({left}, {right})"


def cast(expr: str, kind: str) -> str:
    """显式类型强转。"""
    return f"CAST({expr} AS {_CAST_TYPES[kind]})"


def trim_chars() -> str:
    """``str.strip()`` 去掉的那套 ASCII 空白：SQLite 没有转义串，用 ``char()`` 拼。"""
    return "' '||char(9)||char(10)||char(11)||char(12)||char(13)"


def has_text(column: str) -> str:
    """去掉首尾空白后仍有内容。"""
    return f"trim({column}, {trim_chars()}) <> ''"


def json_array_contains(column: str, value: str) -> str:
    """JSON 数组里有没有这个标量（布尔谓词）。"""
    return f"EXISTS (SELECT 1 FROM json_each({column}) v WHERE v.value = {value})"


def json_array_append(column: str, value: str) -> str:
    """把标量追加到 JSON 数组末尾。"""
    return f"json_insert({column}, '$[#]', {value})"


def advisory_xact_lock(param: str = ":key") -> str:
    """SQLite 单写者，靠事务串行，不需要跨进程锁：返回一条空转语句。"""
    return "SELECT 1"


def pick_one_per(source: str, columns: str, partition_by: str, order_by: str) -> str:
    """每个 ``partition_by`` 组合只留一行：窗口序号 + 外层过滤。"""
    return (
        f"SELECT {columns} FROM ("
        f"SELECT {source}.*, "
        f"ROW_NUMBER() OVER (PARTITION BY {partition_by} ORDER BY {order_by}) AS _pick "
        f"FROM {source}"
        f") _picked WHERE _pick = 1 ORDER BY {partition_by}, {order_by}"
    )
