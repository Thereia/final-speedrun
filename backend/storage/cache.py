
from __future__ import annotations

import time
from typing import Callable, Protocol


class Cache(Protocol):

    async def get(self, key: str) -> str | None:
        ...

    async def set(self, key: str, value: str, ttl: int | None = None) -> None:
        ...

    async def delete(self, key: str) -> None:
        ...


class RedisCache:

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
            await client.setex(key, ttl, value)

    async def delete(self, key: str) -> None:
        await (await self._client()).delete(key)


class InMemoryCache:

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
