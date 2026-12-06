"""跨测试模块共用的夹具与装配常量。

为什么有这个文件：``chat_test_utils`` 与 ``notebook_test_utils`` 曾经各抄一份
``headers_for`` / ``FakeRedis`` / 用户生成器，抄错一处就是两类用例口径不一致。
现在这几样只有这一份实现，两个旧模块只做 re-export，所以

    from notebook_test_utils import make_db, headers_for

这类老导入仍然照旧可用（不需要改一行用例体）。

作用域与代价（每一项在同一夹具的 docstring 里再写一遍）：

===============  =========  ================================================
夹具             作用域      代价
===============  =========  ================================================
``db``           function   每条用例新建一个 NullPool 引擎、用完 dispose。
                            代价是每条用例多花几十毫秒建连接；换来的是连接
                            绝不跨 event loop（连接池会把连接绑在创建它的
                            loop 上，换到下一个用例的 loop 就报
                            "Event loop is closed"，见已知债务 5）。
``fake_redis``   function   纯字典，零成本；每条用例一份，计数互不串。
``api_client``   function   进程内 TestClient（走 ASGI，不起端口），几十毫秒。
``user``         function   只生成一个随机字符串，零成本。

用法：

    async def test_x(db, user):   # 需要真实 PostgreSQL
    def test_y(api_client):       # 走 HTTP，不碰真库
"""

from __future__ import annotations

import os
import socket
import sys
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

# --------------------------------------------------------------------------
# 进程级引导：必须在任何 backend 模块被导入之前完成
# （conftest 由 pytest 最先导入，所以放在这里等于给所有用例打了底）
# --------------------------------------------------------------------------

BACKEND_ROOT = Path(__file__).resolve().parents[1]
os.chdir(BACKEND_ROOT)
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

if not (BACKEND_ROOT / ".env").exists():
    os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost:5432/test")
    os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
    os.environ.setdefault("ZHIPU_API_KEY", "test-key")
    os.environ.setdefault("SECRET_KEY", "test-secret")

import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402

# 纯内存用例的默认账号：这批用例自己也是按 "alice" 建笔记本的
DEFAULT_USER = "alice"


# --------------------------------------------------------------------------
# 纯函数式的装配辅助
# --------------------------------------------------------------------------


def db_available() -> bool:
    """真实 PostgreSQL 是否可达（连接超时 1s，避免拖慢测试）。"""
    try:
        from sqlalchemy.engine import make_url

        from config import get_settings

        url = make_url(get_settings().database_url)
        with socket.create_connection((url.host or "localhost", url.port or 5432), timeout=1):
            return True
    except Exception:
        return False


def unique_user(prefix: str = "t_nb") -> str:
    """唯一的测试用户名：真实库用例靠它隔离数据，收尾交给 cleanup_user()。"""
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def headers_for(user_id: str = DEFAULT_USER) -> dict[str, str]:
    """签一个真实可用的 Bearer 头（不连库，只依赖 SECRET_KEY）。"""
    from modules.auth.jwt import create_access_token

    token, _jti = create_access_token(user_id)
    return {"Authorization": f"Bearer {token}"}


def requires_db(test):
    """真实服务用例：打 integration 标记，并在依赖不可达时跳过。"""
    return pytest.mark.integration(
        pytest.mark.skipif(
            not db_available(), reason="需要真实 PostgreSQL（连接不可达时跳过）"
        )(test)
    )


class FakeRedis:
    """鉴权（黑名单）/ 限流 / 缓存都只用这几个方法，语义对齐 decode_responses=True。

    字段就是断言面：
    - ``values``：字符串键值（黑名单、偏好缓存…）
    - ``expires``：set / setex / expire 写进去的 TTL（秒）
    - ``deleted``：delete() 走过的键（断言缓存失效用）
    - ``counters``：incr() 的计数（限流按窗口计数）
    """

    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.expires: dict[str, int] = {}
        self.deleted: list[str] = []
        self.counters: dict[str, int] = {}

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value, ex=None):
        self.values[key] = value
        if ex is not None:
            self.expires[key] = ex
        return True

    async def setex(self, key, ttl, value):
        self.values[key] = value
        self.expires[key] = ttl
        return True

    async def delete(self, *keys):
        for key in keys:
            self.deleted.append(key)
            self.values.pop(key, None)
        return 0

    async def exists(self, key):
        return 1 if key in self.values else 0

    async def incr(self, key):
        self.counters[key] = self.counters.get(key, 0) + 1
        return self.counters[key]

    async def expire(self, key, ttl):
        self.expires[key] = ttl
        return True


@asynccontextmanager
async def make_db():
    """每个测试独立的 NullPool 引擎，避免连接池跨事件循环复用。

    yields 一个 session 工厂（async context manager），提交/回滚语义与
    storage.database.get_session 一致。
    """
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    from config import get_settings

    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    maker = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def session_factory():
        async with maker() as session:
            try:
                yield session
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    try:
        yield session_factory
    finally:
        await engine.dispose()


# --------------------------------------------------------------------------
# 夹具
# --------------------------------------------------------------------------


@pytest_asyncio.fixture
async def db():
    """真实 PostgreSQL 的 session 工厂。作用域：function。

    每条用例新建一个引擎（NullPool）并在结束时 dispose：代价是几十毫秒的建
    连接时间，换来"连接绝不跨 event loop 复用"这条硬约束。**不要**改成
    session/module 作用域，也别换回带连接池的引擎——那正是 Event loop is
    closed 的来源（已知债务 5）。

    库不可达时 skip（而不是 fail）：没有 PG 的机器上这批用例本来就跑不了。
    """
    if not db_available():
        pytest.skip("需要真实 PostgreSQL（连接不可达时跳过）")
    async with make_db() as session_factory:
        yield session_factory


@pytest.fixture
def fake_redis(monkeypatch) -> FakeRedis:
    """内存假 Redis，并把它接到 storage.redis_client。作用域：function。

    代价为零（纯字典）；每条用例一份，限流计数与黑名单互不串味。
    """
    from storage import redis_client as redis_module

    fake = FakeRedis()
    monkeypatch.setattr(redis_module, "redis_client", fake)
    return fake


@pytest.fixture
def api_client(fake_redis):
    """已接好鉴权头与 Redis 替身的 HTTP 客户端。作用域：function。

    同步 TestClient，走进程内 ASGI（不起端口，所以不依赖 uvicorn）；刻意不用
    ``with TestClient(...)`` 打开，因此不跑 lifespan——不会去连真实 PostgreSQL
    与真实 Redis。代价：每条用例新建一个客户端，几十毫秒。

    默认头是 DEFAULT_USER（纯内存用例按 "alice" 建笔记本）；用例里显式传
    ``headers=headers_for("bob")`` 会覆盖它，跨账号用例照旧可用。
    """
    from fastapi.testclient import TestClient

    from main import app

    client = TestClient(app)
    client.headers.update(headers_for(DEFAULT_USER))
    try:
        yield client
    finally:
        client.close()


@pytest.fixture
def user() -> str:
    """唯一测试用户名（形如 ``t_nb_1a2b3c4d5e``）。作用域：function。

    成本为零，只生成字符串；真实库用例用它隔离数据，收尾调 cleanup_user()。
    """
    return unique_user()
