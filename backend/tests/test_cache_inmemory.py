"""InMemoryCache 端口的行为测试（不连真实 Redis）。

InMemoryCache 只给测试与本地单机用，这里守的是端口语义本身：
取回写入的值、TTL 到点即失效、delete 清掉。
"""

import pytest

from storage.cache import InMemoryCache


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.mark.asyncio
async def test_inmemory_cache_get_set_ttl_delete():
    clock = _Clock()
    cache = InMemoryCache(clock=clock)

    await cache.set("prefs:alice", '{"depth": "deep"}', ttl=10)
    assert await cache.get("prefs:alice") == '{"depth": "deep"}'

    clock.now = 9.9
    assert await cache.get("prefs:alice") == '{"depth": "deep"}'
    clock.now = 10.0
    assert await cache.get("prefs:alice") is None, "TTL 到点必须失效"

    await cache.set("prefs:bob", "x")
    await cache.delete("prefs:bob")
    assert await cache.get("prefs:bob") is None
