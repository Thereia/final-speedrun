
from __future__ import annotations

import time
from typing import Any, Callable


class InMemoryRedis:

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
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

    async def set(self, key: str, value: Any, ex: int | None = None) -> bool:
        self._values[key] = str(value)
        if ex is None:
            self._expires.pop(key, None)
        else:
            self._expires[key] = self._clock() + int(ex)
        return True

    async def setex(self, key: str, ttl: int, value: Any) -> bool:
        return await self.set(key, value, ex=ttl)

    async def exists(self, key: str) -> int:
        self._purge(key)
        return 1 if key in self._values else 0

    async def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            self._purge(key)
            if self._values.pop(key, None) is not None:
                removed += 1
            self._expires.pop(key, None)
        return removed

    async def incr(self, key: str) -> int:
        self._purge(key)
        value = int(self._values.get(key, 0)) + 1
        self._values[key] = str(value)
        return value

    async def expire(self, key: str, ttl: int) -> bool:
        self._purge(key)
        if key not in self._values:
            return False
        self._expires[key] = self._clock() + int(ttl)
        return True

    def pipeline(self, transaction: bool = False) -> "InMemoryPipeline":
        return InMemoryPipeline(self)


class InMemoryPipeline:

    def __init__(self, store: InMemoryRedis) -> None:
        self._store = store
        self._ops: list[tuple[str, tuple, dict]] = []

    async def __aenter__(self) -> "InMemoryPipeline":
        return self

    async def __aexit__(self, *_exc) -> None:
        self._ops.clear()

    def set(self, key: str, value: Any, ex: int | None = None) -> "InMemoryPipeline":
        self._ops.append(("set", (key, value), {"ex": ex}))
        return self

    def incr(self, key: str) -> "InMemoryPipeline":
        self._ops.append(("incr", (key,), {}))
        return self

    def expire(self, key: str, ttl: int) -> "InMemoryPipeline":
        self._ops.append(("expire", (key, ttl), {}))
        return self

    def delete(self, *keys: str) -> "InMemoryPipeline":
        self._ops.append(("delete", keys, {}))
        return self

    async def execute(self) -> list[Any]:
        results = []
        for name, args, kwargs in self._ops:
            results.append(await getattr(self._store, name)(*args, **kwargs))
        self._ops.clear()
        return results
