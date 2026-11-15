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
    """初始化数据库（创建表 + pgvector 扩展）"""
    async with engine.begin() as conn:
        # 创建 pgvector 扩展
        await conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        # 创建所有表
        await Base.metadata.create_all(conn)
        logger.info("database_initialized")


async def close_db():
    """关闭数据库连接"""
    await engine.dispose()
    logger.info("database_closed")
