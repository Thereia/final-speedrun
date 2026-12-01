"""测试用：把方言临时切成 SQLite。

拆包之后方言在**导入时**选定，所以不能直接改函数，要改配置、清缓存、重新加载
``storage.dialect``。仓库层都是 ``from storage import dialect`` 再按属性调用，
重新加载后自然拿到另一份；直接 ``from storage.dialect import f`` 的模块不会被

这个 helper 只管测试：线上进程只选一次，不存在运行时切换。
"""

from __future__ import annotations

import contextlib
import importlib
import os

SQLITE_URL = "sqlite+aiosqlite:///./data/_dialect_test_only.db"


@contextlib.contextmanager
def sqlite_dialect():
    import config
    import storage.dialect as dialect

    old = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = SQLITE_URL
    config.get_settings.cache_clear()
    importlib.reload(dialect)
    try:
        yield dialect
    finally:
        if old is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = old
        config.get_settings.cache_clear()
        importlib.reload(dialect)
