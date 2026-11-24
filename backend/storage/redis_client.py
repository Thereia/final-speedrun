import redis.asyncio as redis
from config import get_settings
import structlog
from typing import Optional

logger = structlog.get_logger()
settings = get_settings()

# Redis 连接池
redis_client: Optional[redis.Redis] = None


async def init_redis():
    """初始化 Redis 连接池"""
    global redis_client
    redis_client = await redis.from_url(
        settings.redis_url,
        encoding="utf-8",
        decode_responses=True,
    )
    logger.info("redis_initialized")


async def close_redis():
    """关闭 Redis 连接"""
    global redis_client
    if redis_client:
        await redis_client.close()
        logger.info("redis_closed")


async def get_redis() -> redis.Redis:
    """获取 Redis 客户端"""
    if redis_client is None:
        raise RuntimeError("Redis not initialized")
    return redis_client
