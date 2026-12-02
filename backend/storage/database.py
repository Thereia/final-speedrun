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
    """同一份代码支持两种库，唯一的分辨点就是 URL 的 scheme。"""
    return url.startswith("sqlite")


IS_SQLITE = _is_sqlite(settings.database_url)

# 异步引擎
# echo 由 DB_ECHO 单独控制（默认关）：打印出来的 SQL 会带上向量参数，
# 开发环境按 APP_ENV 自动开 echo 时，一条 SELECT 就能刷掉几十 KB 日志。
#
# 连接参数的差异只在这一处：PostgreSQL 要连接池上限；SQLite 单文件，连接是
# 线程绑定的，要放开 check_same_thread（aiosqlite 在自己的线程里跑）。
_engine_kwargs: dict = {"echo": settings.db_echo}
if IS_SQLITE:
    _engine_kwargs["connect_args"] = {"check_same_thread": False}
else:
    _engine_kwargs["pool_size"] = settings.database_pool_size
    _engine_kwargs["max_overflow"] = settings.database_max_overflow

def _ensure_sqlite_dir(url: str) -> None:
    """SQLite 的父目录要先存在，否则 aiosqlite 报 unable to open database file。

    本地形态第一次启动时这个目录还不存在（仓库里不放数据文件），所以建库前先建目录。
    内存库（`sqlite+aiosqlite://` 后面没路径）跳过。
    """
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

# 会话工厂
async_session_maker = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)

# 建表串行化用的 advisory lock 键：同库所有进程必须一致，取个固定常量即可。
# 不要换成 hash(数据库名) 之类：每次重启算出来的值必须相同，否则锁不住。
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
    """初始化数据库（创建 pgvector 扩展 + 所有表）

    注意 SQLAlchemy 2.x 的两个约束，写错了只在真正连库时才暴露：
    1. execute() 不接受裸字符串，必须用 text() 包一层
    2. metadata.create_all 是同步 API，作用在 AsyncConnection 上必须走 run_sync

    多 worker 同时启动时，create_all 的 checkfirst 不是原子的：两个进程都查到
    「表不存在」，就都会去建，输的那个撞 pg_type 唯一索引直接崩（实测 6 进程 5 崩，
    错误是 duplicate key ... pg_type_typname_nsp_index）。所以先把「查 + 建」
    串行化：事务级 advisory lock，提交时自动释放，进程崩了也不留死锁。
    """
    async with engine.begin() as conn:
        if not IS_SQLITE:
            # 必须最先抢锁：锁要覆盖下面「建扩展 + 检查 + 建表」整个窗口
            await conn.execute(
                text("SELECT pg_advisory_xact_lock(:key)"), {"key": _SCHEMA_LOCK_KEY}
            )
            # 创建 pgvector 扩展
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        # SQLite 没有扩展与 advisory lock：单写者，create_all 本身就是串行的
        # 创建所有表
        await conn.run_sync(Base.metadata.create_all)
        logger.info("database_initialized", dialect="sqlite" if IS_SQLITE else "postgresql")


async def close_db():
    """关闭数据库连接"""
    await engine.dispose()
    logger.info("database_closed")
