"""本地内存替身：命令面与 Redis 一致，语义按项目实际用法断言。

只测项目真正用到的命令（get / set(ex=) / setex / exists / delete / incr /
expire / pipeline）。这不是通用 Redis 兼容层，别按 Redis 文档全部行为要求它。
"""

from __future__ import annotations

import pytest

from storage import redis_client as backend
from storage.memory_store import InMemoryRedis


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.mark.asyncio
async def test_set_get_and_delete():
    store = InMemoryRedis()
    await store.set("k", "v")
    assert await store.get("k") == "v"
    assert await store.exists("k") == 1
    assert await store.delete("k") == 1
    assert await store.get("k") is None


@pytest.mark.asyncio
async def test_ttl_expires_on_read():
    clock = FakeClock()
    store = InMemoryRedis(clock=clock)
    await store.set("k", "v", ex=10)

    clock.now += 9
    assert await store.get("k") == "v"
    clock.now += 2
    assert await store.get("k") is None
    assert await store.exists("k") == 0


@pytest.mark.asyncio
async def test_incr_and_expire_like_rate_limit():
    """限流就是这么用的：先 incr，首次（返回 1）再 expire。"""
    clock = FakeClock()
    store = InMemoryRedis(clock=clock)

    assert await store.incr("rl") == 1
    await store.expire("rl", 60)
    assert await store.incr("rl") == 2

    clock.now += 61
    assert await store.incr("rl") == 1  # 窗口重置


@pytest.mark.asyncio
async def test_pipeline_runs_in_order():
    """登录失败计数：pipeline 里 incr + expire，一次执行。"""
    store = InMemoryRedis()
    async with store.pipeline(transaction=False) as pipe:
        pipe.incr("fail")
        pipe.expire("fail", 300)
        results = await pipe.execute()

    assert results == [1, True]
    assert await store.get("fail") == "1"
    assert "fail" in store._expires


@pytest.mark.asyncio
async def test_set_overwrites_ttl():
    """重新 set 不带 ex 时要把旧 TTL 清掉（账号状态换时刻就是这条）。"""
    clock = FakeClock()
    store = InMemoryRedis(clock=clock)
    await store.set("k", "1", ex=5)
    await store.set("k", "2")
    clock.now += 100
    assert await store.get("k") == "2"


def test_memory_url_selection(monkeypatch):
    monkeypatch.setattr(backend.settings, "redis_url", "memory://")
    assert backend._use_memory() is True

    monkeypatch.setattr(backend.settings, "redis_url", "")
    assert backend._use_memory() is True

    monkeypatch.setattr(backend.settings, "redis_url", "redis://127.0.0.1:6379/0")
    assert backend._use_memory() is False


@pytest.mark.asyncio
async def test_init_redis_picks_memory(monkeypatch):
    monkeypatch.setattr(backend.settings, "redis_url", "memory://")
    await backend.init_redis()
    try:
        client = await backend.get_redis()
        assert isinstance(client, InMemoryRedis)
    finally:
        await backend.close_redis()
        assert backend.redis_client is None
