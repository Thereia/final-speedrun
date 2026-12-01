"""SQL 方言片段：全仓唯一知道 PostgreSQL 与 SQLite 写法差别的地方。

选择发生在**导入时**，不是每次调用时：这里看一次 ``DATABASE_URL``，从
``postgres.py`` 或 ``sqlite.py`` 里导入一套同名函数。之后仓库层写
``dialect.sql_now()``，拿到的就是当前库那份实现，运行时没有任何判断。

两份实现必须同名同签名，由 ``tests/test_dialect_fragments.py`` 把两边都真执行一遍
来守：SQLite 那份用标准库 ``sqlite3`` 跑真语句，漏改一边当场红。

测试里要临时切方言（同一个进程内）：改 ``config.get_settings`` 的返回值后
``importlib.reload(storage.dialect)``。仓库层都是 ``dialect.xxx()`` 的属性访问，
重新加载后自然拿到另一份。
"""

from __future__ import annotations

import uuid
from typing import Any

from config import get_settings

POSTGRES = "postgresql"
SQLITE = "sqlite"


def _pick() -> str:
    url = get_settings().database_url
    return SQLITE if url.startswith("sqlite") else POSTGRES


IMPL = _pick()

if IMPL == SQLITE:
    from storage.dialect.sqlite import *  # noqa: F401,F403
else:
    from storage.dialect.postgres import *  # noqa: F401,F403


def current_dialect() -> str:
    """当前进程用的是哪种方言（启动时定好，之后不变）。"""
    return IMPL


def uuid_text(value: Any) -> Any:
    """把 RETURNING / 原始 SQL 读回来的 id 规范成带横线的字符串。

    与方言无关，所以只写这一份：PG 的 uuid 列回来是 ``uuid.UUID``，SQLite 的
    ``CHAR(32)`` 回来是 32 位十六进制，对外都转成同一个形状。None 原样透传。
    """
    if value is None:
        return None
    return str(uuid.UUID(str(value)))
