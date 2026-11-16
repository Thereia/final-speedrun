from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from contextlib import asynccontextmanager
from config import get_settings
from storage.models import Base
import structlog

logger = structlog.get_logger()
settings = get_settings()

# 异步引擎
engine = create_async_engine(
    settings.database_url,
    pool_size=settings.database_pool_size,
    max_overflow=settings.database_max_overflow,
    echo=settings.app_env == "development",
)

# 会话工厂
async_session_maker = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


@asynccontextmanager
async def get_session():
    """异步会话上下文管理器"""
    async with async_session_maker() as session:
        try:
            yield session
            await session.commit()
        except Exception as e:
            await session.rollback()
            logger.error("database_session_error", error=str(e))
            raise
        finally:
            await session.close()


async def init_db():
    """初始化数据库（创建 pgvector 扩展 + 所有表）

    注意 SQLAlchemy 2.x 的两个约束，写错了只在真正连库时才暴露：
    1. execute() 不接受裸字符串，必须用 text() 包一层
    2. metadata.create_all 是同步 API，作用在 AsyncConnection 上必须走 run_sync
    """
    async with engine.begin() as conn:
        # 创建 pgvector 扩展
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        # 创建所有表
        await conn.run_sync(Base.metadata.create_all)
        logger.info("database_initialized")


async def close_db():
    """关闭数据库连接"""
    await engine.dispose()
    logger.info("database_closed")
