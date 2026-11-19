"""偏好读取的 cache-aside 下沉到 PreferenceManager 之后的行为。

seam：假 Redis + 假数据库会话，manager 用真实实现（不打桩 get/save 本身），
所以断言到的是可观察行为：命中不查库、未命中回填、写后失效、Redis 故障降级、
一次对话只落一次库。

跑法（必须以 backend 为 cwd）：
    cd backend && .venv\\Scripts\\python.exe -m pytest tests/test_preference_cache.py -v
"""

import json
import os
import sys
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

if not (BACKEND_ROOT / ".env").exists():
    os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost:5432/test")
    os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
    os.environ.setdefault("ZHIPU_API_KEY", "test-key")

from agent import nodes as nodes_mod
from cache.keys import PREFS_KEY, PREFS_TTL
from preferences import manager as manager_module
from preferences.learner import PreferenceLearner
from preferences.manager import PreferenceManager
from storage.models import UserPreference as UserPreferenceModel


# --------------------------------------------------------------------------
# 测试替身
# --------------------------------------------------------------------------


class _Redis:
    """只实现偏好缓存用到的命令，语义对齐 redis-py（decode_responses=True）。"""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.expires: dict[str, int] = {}
        self.deleted: list[str] = []
        self.fail = False

    def _check(self) -> None:
        if self.fail:
            raise ConnectionError("redis down")

    async def get(self, key: str):
        self._check()
        return self.values.get(key)

    async def setex(self, key: str, ttl: int, value) -> bool:
        self._check()
        self.values[key] = value
        self.expires[key] = ttl
        return True

    async def delete(self, *keys: str) -> int:
        self._check()
        removed = 0
        for key in keys:
            self.deleted.append(key)
            if key in self.values:
                del self.values[key]
                removed += 1
        return removed


class _PreferenceDB:
    """user_preferences 的假数据访问层。

    只读 `session.get(UserPreferenceModel, ...)` 会自增 reads，
    这样"一次对话查了几次偏好"就是可数的。
    """

    def __init__(self) -> None:
        self.rows: dict[str, UserPreferenceModel] = {}
        self.reads = 0

    def seed(self, user_id: str, **fields) -> UserPreferenceModel:
        row = UserPreferenceModel(
            user_id=user_id,
            output_format=fields.get("output_format", "一两行背景引入+公式+适用场景"),
            depth=fields.get("depth", "detailed"),
            example_quality_threshold=fields.get("example_quality_threshold", 70),
            preferences_data={"preferred_tools": fields.get("preferred_tools", [])},
            updated_at=fields.get("updated_at", datetime.utcnow()),
        )
        self.rows[user_id] = row
        return row

    @asynccontextmanager
    async def _session(self):
        db = self

        class _Session:
            async def get(self, model, user_id):
                assert model is UserPreferenceModel
                db.reads += 1
                return db.rows.get(user_id)

            def add(self, row) -> None:
                db.rows[row.user_id] = row

            async def commit(self) -> None:
                pass

            async def close(self) -> None:
                pass

        yield _Session()

    def session_factory(self):
        return self._session()


# --------------------------------------------------------------------------
# fixtures
# --------------------------------------------------------------------------


@pytest.fixture
def redis(monkeypatch) -> _Redis:
    from storage import redis_client as redis_module

    fake = _Redis()
    monkeypatch.setattr(redis_module, "redis_client", fake)
    return fake


@pytest.fixture
def db(monkeypatch) -> _PreferenceDB:
    fake = _PreferenceDB()
    # manager 里的 `async with get_session()` 是模块属性查找，改这里就能换掉数据源
    monkeypatch.setattr(manager_module, "get_session", fake.session_factory)
    return fake


@pytest.fixture
def manager() -> PreferenceManager:
    return PreferenceManager()


def _key(user_id: str = "alice") -> str:
    return PREFS_KEY.format(user_id=user_id)


# --------------------------------------------------------------------------
# 读路径：命中不查库 / 未命中回填
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cache_miss_reads_db_and_fills_cache(redis, db, manager):
    db.seed("alice", depth="deep")

    pref = await manager.get("alice")

    assert pref.depth == "deep"
    assert db.reads == 1
    assert json.loads(redis.values[_key()])["depth"] == "deep"
    assert redis.expires[_key()] == PREFS_TTL


@pytest.mark.asyncio
async def test_cache_hit_skips_db(redis, db, manager):
    await manager.get("alice")
    db.reads = 0

    pref = await manager.get("alice")

    assert pref.user_id == "alice"
    assert db.reads == 0, "命中 Redis 时不应再查 user_preferences"


@pytest.mark.asyncio
async def test_get_effective_config_also_hits_cache(redis, db, manager):
    """Agent 节点走 get_effective_config，它内部同样是一次带缓存的 get。"""
    db.seed("alice", depth="deep")
    await manager.get_effective_config("alice")
    db.reads = 0

    config = await manager.get_effective_config("alice")

    assert config["depth"] == "deep"
    assert config["example_quality_threshold"] == 0.7
    assert db.reads == 0


@pytest.mark.asyncio
async def test_corrupted_cache_is_a_miss_and_gets_repaired(redis, db, manager):
    redis.values[_key()] = "{not-json"

    pref = await manager.get("alice")

    assert pref.user_id == "alice"
    assert db.reads == 1
    assert json.loads(redis.values[_key()])["user_id"] == "alice"


# --------------------------------------------------------------------------
# 失败降级：Redis 故障不能变成 5xx
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_redis_down_falls_back_to_db(redis, db, manager):
    db.seed("alice", depth="deep")
    redis.fail = True

    pref = await manager.get("alice")

    assert pref.depth == "deep"
    assert db.reads == 1


@pytest.mark.asyncio
async def test_cache_write_failure_does_not_break_read(redis, db, manager, monkeypatch):
    """读缓存正常、回填失败：本次返回照旧，只是这一次没缓存上。"""
    db.seed("alice", depth="deep")

    async def _boom(key, ttl, value):
        raise ConnectionError("redis write down")

    monkeypatch.setattr(redis, "setex", _boom)

    pref = await manager.get("alice")

    assert pref.depth == "deep"
    assert db.reads == 1


# --------------------------------------------------------------------------
# 写路径：保存后失效，下一次 get 读到新值
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_save_invalidates_cache_and_next_get_reads_new_value(redis, db, manager):
    db.seed("alice", depth="detailed")
    await manager.get("alice")  # 先回填缓存
    assert _key() in redis.values

    pref = await manager.get("alice")
    pref.depth = "brief"
    await manager.save(pref)

    assert _key() not in redis.values, "save() 之后旧缓存必须失效"
    assert _key() in redis.deleted

    db.reads = 0
    fresh = await manager.get("alice")

    assert fresh.depth == "brief"
    assert db.reads == 1, "失效后应由下一次 get 重新落库读取"
    assert json.loads(redis.values[_key()])["depth"] == "brief"


@pytest.mark.asyncio
async def test_save_survives_redis_failure(redis, db, manager):
    """缓存失效失败不该让保存失败：库写成功就是成功。"""
    redis.fail = True

    pref = await manager.get("alice")  # 降级读库（默认值）
    pref.depth = "brief"
    await manager.save(pref)

    assert db.rows["alice"].depth == "brief"


# --------------------------------------------------------------------------
# 一次对话请求只落一次库
# --------------------------------------------------------------------------


def _state(user_id: str = "alice") -> dict:
    return {
        "user_id": user_id,
        "session_id": "sess-PREF-1",
        "messages": [],
    }


@pytest.mark.asyncio
async def test_one_chat_turn_reads_user_preferences_once(redis, db, manager):
    """同一次对话：learner 先读一次，Agent 的 load_user_context 再读一次。

    两次读都走 PreferenceManager.get()，第二次命中 learner 那次回填的缓存，
    所以 user_preferences 只被查一次。
    """
    db.seed("alice", depth="deep")
    learner = PreferenceLearner()

    await learner.learn(user_id="alice", user_message="讲一下 FIRST 集")
    state = await nodes_mod.load_user_context(_state())

    assert state["user_preference"]["depth"] == "deep"
    assert db.reads == 1, f"一次对话落了 {db.reads} 次库"


@pytest.mark.asyncio
async def test_rule_hit_writes_then_agent_sees_fresh_value(redis, db, manager):
    """规则命中会 save()：缓存被失效，Agent 节点读到的是刚写入的值。

    这里的第二次读属于写路径（save 的 upsert 本身要读一次行），不是读路径的双查。
    """
    db.seed("alice", depth="detailed")
    learner = PreferenceLearner()

    await learner.learn(user_id="alice", user_message="再详细点")
    state = await nodes_mod.load_user_context(_state())

    assert db.rows["alice"].depth == "deep"
    assert state["user_preference"]["depth"] == "deep"


# 只依赖内存替身 / 纯函数，不连 PostgreSQL、Redis 或外部 LLM
pytestmark = pytest.mark.unit
