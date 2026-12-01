import redis.asyncio as redis
from config import get_settings
import structlog
from typing import Optional

logger = structlog.get_logger()
settings = get_settings()

# Redis 连接池。本地形态下这里放的是 InMemoryRedis（同命令面），不是连接。
redis_client: Optional[object] = None

#: ``REDIS_URL`` 写这个（或留空）就用进程内替身，不连外部服务。
MEMORY_URL = "memory://"


def _use_memory() -> bool:
    return settings.redis_url in ("", MEMORY_URL)


async def init_redis():
    """初始化缓存后端：线上连 Redis，本地用内存替身。二选一只在这一处。"""
    global redis_client
    if _use_memory():
        from storage.memory_store import InMemoryRedis

        redis_client = InMemoryRedis()
        logger.info("redis_initialized", backend="memory")
        return
    redis_client = await redis.from_url(
        settings.redis_url,
        encoding="utf-8",
        decode_responses=True,
    )
    logger.info("redis_initialized", backend="redis")


async def close_redis():
    """关闭 Redis 连接（内存替身没有连接可关）。"""
    global redis_client
    if redis_client is None:
        return
    if _use_memory():
        redis_client = None
        logger.info("redis_closed", backend="memory")
        return
    await redis_client.close()
    redis_client = None
    logger.info("redis_closed", backend="redis")


async def get_redis():
    """获取缓存客户端。线上是 Redis，本地是内存替身。"""
    if redis_client is None:
        raise RuntimeError("Redis not initialized")
    return redis_client
