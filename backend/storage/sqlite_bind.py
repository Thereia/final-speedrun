"""SQLite 参数规范化：在驱动之前把 UUID / 时间换成能绑定的值。

为什么要这一层
--------------
仓库层的 SQL 是 ``text()`` 原生语句，参数直接进驱动。asyncpg 认得 ``uuid.UUID`` 与
``datetime``；sqlite3 **都不认**（``type 'UUID' is not supported`` /
``type 'datetime.datetime' is not supported``）。而 ``Uuid`` 列在 SQLite 上落的是
``CHAR(32)``（32 位十六进制，无横线），带横线的字符串即使能绑定也匹配 0 行。

逐个仓库手改 ``uuid_param(...)`` 有 200 多个参数点，漏一个就是「静默 0 行」。
所以收在一个连接级事件里：**只对 ``TextClause``** 做转换，ORM 表达式不动
（那边的类型处理器自己负责）。

约定：
- UUID → 32 位十六进制字符串；
- datetime → ``YYYY-MM-DD HH:MM:SS.ffffff``（UTC、无时区后缀），与 SQLAlchemy 的
  DateTime 在 SQLite 上的存储格式一致，字典序即时间序；
- list/tuple 里的元素同样转换（``any_param`` 之外的调用点也会传 uuid 列表）。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import event
from sqlalchemy.sql.elements import TextClause

_DATETIME_FORMAT = "%Y-%m-%d %H:%M:%S.%f"


def normalise_value(value):
    if isinstance(value, uuid.UUID):
        return value.hex
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).strftime(_DATETIME_FORMAT)
    if isinstance(value, (list, tuple)):
        return [normalise_value(item) for item in value]
    return value


def normalise_params(params):
    if not params:
        return params
    return {key: normalise_value(value) for key, value in params.items()}


def install(engine) -> None:
    """给异步引擎装上参数规范化（只影响 SQLite）。"""

    @event.listens_for(engine.sync_engine, "before_execute", retval=True)
    def _normalise(conn, clauseelement, multiparams, params, execution_options):
        if not isinstance(clauseelement, TextClause):
            return clauseelement, multiparams, params
        return (
            clauseelement,
            tuple(normalise_params(p) for p in multiparams),
            normalise_params(params),
        )
