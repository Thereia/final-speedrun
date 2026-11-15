import redis.asyncio as redis
from config import get_settings
import structlog
import json
from typing import Any, Optional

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


class RedisCache:
    """Redis 缓存工具类"""
    
    def __init__(self, client: redis.Redis):
        self.client = client
    
    async def get(self, key: str) -> Optional[Any]:
        """获取缓存"""
        value = await self.client.get(key)
        if value:
            return json.loads(value)
        return None
    
    async def set(self, key: str, value: Any, ttl: int = 300):
        """设置缓存（默认 5 分钟）"""
        await self.client.set(key, json.dumps(value), ex=ttl)
    
    async def delete(self, key: str):
        """删除缓存"""
        await self.client.delete(key)
    
    async def exists(self, key: str) -> bool:
        """检查缓存是否存在"""
        return await self.client.exists(key) > 0
