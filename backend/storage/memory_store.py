"""本地形态的 Redis 替身：同一个命令面，存在进程内存里。

为什么不是「把 Redis 从代码里删掉」
----------------------------------
登录黑名单、登录失败锁定、限流、偏好缓存这四处都按 Redis 的命令写（``get`` /
``set(ex=)`` / ``incr`` / ``expire`` / ``pipeline``）。删掉它们等于重写鉴权与限流。

这里提供一个**同命令面**的对象，``storage/redis_client.init_redis()`` 按配置二选一：
线上拿真的 Redis 客户端，本地拿它。四处调用方一行不用改。

边界（写清楚，不假装）：
- 只在单进程内有效：多 worker 时每个进程各有一份，登录黑名单/限流不跨进程；
- 不持久化：进程重启即清空；
- 只实现项目实际用到的命令，不做通用 Redis 兼容层。
"""

from __future__ import annotations

import time
from typing import Any, Callable


class InMemoryRedis:
    """``redis.asyncio.Redis`` 的最小替身（decode_responses=True 语义）。"""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._values: dict[str, str] = {}
        self._expires: dict[str, float] = {}

    # -- 内部 ---------------------------------------------------------

    def _purge(self, key: str) -> None:
        deadline = self._expires.get(key)
        if deadline is not None and deadline <= self._clock():
            self._values.pop(key, None)
            self._expires.pop(key, None)

    # -- 命令 ---------------------------------------------------------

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
    """``redis.asyncio`` 的 pipeline：把命令排队，``execute()`` 时按序执行。"""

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
