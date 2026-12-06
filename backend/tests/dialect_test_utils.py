
from __future__ import annotations

import contextlib
import importlib
import os

SQLITE_URL = "sqlite+aiosqlite:///./data/_dialect_test_only.db"


@contextlib.contextmanager
def sqlite_dialect():
    import config
    import storage.dialect as dialect
    import storage.vector_store as vector_store

    old = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = SQLITE_URL
    config.get_settings.cache_clear()
    importlib.reload(dialect)
    importlib.reload(vector_store)
    try:
        yield dialect
    finally:
        if old is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = old
        config.get_settings.cache_clear()
        importlib.reload(dialect)
        importlib.reload(vector_store)
