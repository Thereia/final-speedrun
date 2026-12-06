import asyncio
import contextlib
from pathlib import Path

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from contextlib import asynccontextmanager
from config import get_settings
from storage.models import Base
import structlog

logger = structlog.get_logger()
settings = get_settings()


def _is_sqlite(url: str) -> bool:
    return url.startswith("sqlite")


IS_SQLITE = _is_sqlite(settings.database_url)

_engine_kwargs: dict = {"echo": settings.db_echo}
if IS_SQLITE:
    _engine_kwargs["connect_args"] = {"check_same_thread": False}
else:
    _engine_kwargs["pool_size"] = settings.database_pool_size
    _engine_kwargs["max_overflow"] = settings.database_max_overflow

def _ensure_sqlite_dir(url: str) -> None:
    prefix = "sqlite+aiosqlite:///"
    if not url.startswith(prefix):
        return
    raw = url[len(prefix):]
    if not raw or raw.startswith(":memory:") or raw.startswith("file:"):
        return
    path = Path(raw)
    if path.parent and not path.parent.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        logger.info("sqlite_dir_created", path=str(path.parent))


if IS_SQLITE:
    _ensure_sqlite_dir(settings.database_url)

engine = create_async_engine(settings.database_url, **_engine_kwargs)

if IS_SQLITE:

    from storage.sqlite_bind import install as _install_sqlite_bind

    _install_sqlite_bind(engine)

    @event.listens_for(engine.sync_engine, "connect")
    def _sqlite_pragmas(dbapi_connection, _record) -> None:
        """每个连接都要重新设一遍，PRAGMA 是连接级的。

        - ``foreign_keys=ON``：删除笔记本靠 CASCADE，SQLite 默认是关的；
        - ``journal_mode=WAL``：读写不互相堵；
        - ``busy_timeout=5000``：写冲突等 5 秒再报错，而不是立刻 database is locked。
        """
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.close()

async_session_maker = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)

_SCHEMA_LOCK_KEY = 731029


@asynccontextmanager
async def get_session():
    """异步会话上下文管理器。

    取消处理很关键：浏览器刷新/关闭会取消在途请求，Starlette 向任务抛
    asyncio.CancelledError。它继承自 BaseException 而不是 Exception，
    所以 `except Exception` 接不住——回滚会被跳过，连接可能漏回连接池，
    表现为「越用越慢，最后所有查库请求挂起」。

    另外在已取消的上下文里再 await 会立刻再抛 CancelledError，
    因此清理动作统一 suppress，否则 close 也执行不完。
    """
    async with async_session_maker() as session:
        try:
            yield session
            await session.commit()
        except asyncio.CancelledError:
            with contextlib.suppress(BaseException):
                await session.rollback()
            raise
        except Exception as e:
            await session.rollback()
            logger.error("database_session_error", error=str(e))
            raise
        finally:
            with contextlib.suppress(BaseException):
                await session.close()


async def init_db():
    async with engine.begin() as conn:
        if not IS_SQLITE:
            await conn.execute(
                text("SELECT pg_advisory_xact_lock(:key)"), {"key": _SCHEMA_LOCK_KEY}
            )
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.run_sync(Base.metadata.create_all)
        logger.info("database_initialized", dialect="sqlite" if IS_SQLITE else "postgresql")


async def close_db():
    await engine.dispose()
    logger.info("database_closed")
