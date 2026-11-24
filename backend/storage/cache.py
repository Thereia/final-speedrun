"""缓存端口：让偏好缓存不绑死 Redis。

生产默认仍然是 ``RedisCache``；``InMemoryCache`` 只给测试与本地单机用。
两者都只实现偏好缓存实际需要的最小子集（get/set/delete/incr/expire/ping），
不做 JSON 编解码——序列化由调用方（preferences/manager.py）负责。
"""

from __future__ import annotations

import time
from typing import Callable, Protocol


class Cache(Protocol):
    """偏好缓存用到的最小命令集。"""

    async def get(self, key: str) -> str | None:
        ...

    async def set(self, key: str, value: str, ttl: int | None = None) -> None:
        ...

    async def delete(self, key: str) -> None:
        ...

    async def incr(self, key: str) -> int:
        ...

    async def expire(self, key: str, ttl: int) -> None:
        ...

    async def ping(self) -> bool:
        """健康检查：进程能连上缓存后端时为 True。"""
        ...


class RedisCache:
    """``Cache`` 的 Redis 实现。

    每次操作才去取连接，不在构造时连库：``PreferenceManager`` 在模块导入期
    就会实例化，而 Redis 初始化发生在应用 lifespan 里。未初始化/连不上时
    照常抛异常，由 manager 的 fail-open 逻辑兜住。
    """

    async def _client(self):
        from storage.redis_client import get_redis

        return await get_redis()

    async def get(self, key: str) -> str | None:
        return await (await self._client()).get(key)

    async def set(self, key: str, value: str, ttl: int | None = None) -> None:
        client = await self._client()
        if ttl is None:
            await client.set(key, value)
        else:
            # 偏好缓存的既有语义就是 SETEX（TTL 必填）；保持一致
            await client.setex(key, ttl, value)

    async def delete(self, key: str) -> None:
        await (await self._client()).delete(key)

    async def incr(self, key: str) -> int:
        return await (await self._client()).incr(key)

    async def expire(self, key: str, ttl: int) -> None:
        await (await self._client()).expire(key, ttl)

    async def ping(self) -> bool:
        return bool(await (await self._client()).ping())


class InMemoryCache:
    """进程内缓存：仅用于测试与本地单机，不跨进程、不持久化。

    ``clock`` 可注入，TTL 断言不必真的 sleep。
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._values: dict[str, str] = {}
        self._expires: dict[str, float] = {}

    def _purge(self, key: str) -> None:
        deadline = self._expires.get(key)
        if deadline is not None and deadline <= self._clock():
            self._values.pop(key, None)
            self._expires.pop(key, None)

    async def get(self, key: str) -> str | None:
        self._purge(key)
        return self._values.get(key)

    async def set(self, key: str, value: str, ttl: int | None = None) -> None:
        self._values[key] = value
        if ttl is None:
            self._expires.pop(key, None)
        else:
            self._expires[key] = self._clock() + ttl

    async def delete(self, key: str) -> None:
        self._values.pop(key, None)
        self._expires.pop(key, None)

    async def incr(self, key: str) -> int:
        self._purge(key)
        value = int(self._values.get(key, 0)) + 1
        self._values[key] = str(value)
        return value

    async def expire(self, key: str, ttl: int) -> None:
        if key in self._values:
            self._expires[key] = self._clock() + ttl

    async def ping(self) -> bool:
        return True
