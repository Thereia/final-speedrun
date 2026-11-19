import asyncio
import contextlib

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from contextlib import asynccontextmanager
from config import get_settings
from storage.models import Base
import structlog

logger = structlog.get_logger()
settings = get_settings()

# 异步引擎
# echo 由 DB_ECHO 单独控制（默认关）：打印出来的 SQL 会带上向量参数，
# 开发环境按 APP_ENV 自动开 echo 时，一条 SELECT 就能刷掉几十 KB 日志。
engine = create_async_engine(
    settings.database_url,
    pool_size=settings.database_pool_size,
    max_overflow=settings.database_max_overflow,
    echo=settings.db_echo,
)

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
        # 必须最先抢锁：锁要覆盖下面「建扩展 + 检查 + 建表」整个窗口
        await conn.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": _SCHEMA_LOCK_KEY}
        )
        # 创建 pgvector 扩展
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        # 创建所有表
        await conn.run_sync(Base.metadata.create_all)
        logger.info("database_initialized")


async def close_db():
    """关闭数据库连接"""
    await engine.dispose()
    logger.info("database_closed")
