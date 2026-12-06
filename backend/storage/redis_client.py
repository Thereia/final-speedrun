import redis.asyncio as redis
from config import get_settings
import structlog
from typing import Optional

logger = structlog.get_logger()
settings = get_settings()

redis_client: Optional[object] = None

MEMORY_URL = "memory://"


def _use_memory() -> bool:
    return settings.redis_url in ("", MEMORY_URL)


async def init_redis():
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
    if redis_client is None:
        raise RuntimeError("Redis not initialized")
    return redis_client
