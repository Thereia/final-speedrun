"""基础设施层测试：异常类、缓存 key 模板、trace_id / 全局异常 / 限流中间件。

跑法（必须以 backend 为 cwd，`python -m pytest` 才会把 backend 放进 sys.path）：

    cd backend && .venv\\Scripts\\python.exe -m pytest tests/test_infra.py -v

限流中间件需要一个 Redis 客户端，这里用内存版假客户端替代，测试不依赖外部服务；
真实 Redis 上的 INCR/EXPIRE 语义没有在本文件覆盖（本地无 Redis 实例）。
"""

import json
import logging
import os
import sys
import uuid
from pathlib import Path

import pytest

# 仓库的 import 根是 backend/（main.py 里是 `from storage.database import ...`）。
# 这样无论用 `python -m pytest` 还是裸 `pytest` 跑，测试都能 import 到被测模块。
BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

# config.Settings 的必填项。仓库里有 .env 时不去覆盖它，避免污染同进程的其他测试。
if not (BACKEND_ROOT / ".env").exists():
    os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost:5432/test")
    os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
    os.environ.setdefault("ZHIPU_API_KEY", "test-key")

from fastapi import FastAPI, HTTPException, Query
from fastapi.testclient import TestClient
from pydantic import BaseModel, field_validator
from starlette.requests import Request

from cache import keys
from exceptions import (
    AppException,
    AuthException,
    NotFoundException,
    PermissionException,
    ValidationError,
)
from middleware.error_handler import setup_exception_handlers
from middleware.rate_limit import is_exempt_path, resolve_rate_limit
from middleware.request_id import RequestIDMiddleware


# --------------------------------------------------------------------------
# exceptions.py
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("exc_factory", "expected_status", "expected_detail"),
    [
        (AuthException, 401, "认证失败"),
        (PermissionException, 403, "无权限"),
        (NotFoundException, 404, "资源不存在"),
        (ValidationError, 422, "请求参数错误"),
    ],
)
def test_exception_status_and_default_detail(exc_factory, expected_status, expected_detail):
    exc = exc_factory()
    assert exc.status_code == expected_status
    assert exc.detail == expected_detail


def test_exceptions_are_app_exceptions():
    """上层用 AppException 统一 catch 时，四个子类都必须被兜住。"""
    for exc_factory in (AuthException, PermissionException, NotFoundException, ValidationError):
        exc = exc_factory()
        assert isinstance(exc, AppException)
        assert isinstance(exc, HTTPException)


def test_exception_custom_detail_is_kept():
    exc = NotFoundException("文档 42 不存在")
    assert exc.detail == "文档 42 不存在"
    assert exc.status_code == 404


# --------------------------------------------------------------------------
# cache/keys.py
# --------------------------------------------------------------------------


def test_prefs_key():
    assert keys.PREFS_KEY.format(user_id="u1") == "prefs:doc:u1"


def test_blacklist_key():
    assert keys.BLACKLIST_KEY.format(jti="abc") == "blacklist:abc"


def test_login_fail_key():
    assert keys.LOGIN_FAIL_KEY.format(username="alice") == "login_fail:alice"


def test_rate_key():
    assert keys.RATE_KEY.format(user_id="u1", window=12345) == "rate:u1:12345"


@pytest.mark.parametrize(
    ("ttl_name", "expected"),
    [
        ("PREFS_TTL", 1800),
        ("LOGIN_FAIL_TTL", 900),
        ("RATE_TTL", 60),
    ],
)
def test_ttl_constants(ttl_name, expected):
    assert getattr(keys, ttl_name) == expected


# --------------------------------------------------------------------------
# middleware/request_id.py
# --------------------------------------------------------------------------


def _request_id_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(RequestIDMiddleware)

    @app.get("/ping")
    async def ping(request: Request):
        return {"trace_id": request.state.trace_id}

    return app


def test_request_id_sets_header_and_state():
    client = TestClient(_request_id_app())
    resp = client.get("/ping")
    assert resp.status_code == 200

    trace_id = resp.headers["X-Trace-Id"]
    assert uuid.UUID(trace_id).version == 4
    assert resp.json()["trace_id"] == trace_id


def test_request_id_is_unique_per_request():
    client = TestClient(_request_id_app())
    first = client.get("/ping").headers["X-Trace-Id"]
    second = client.get("/ping").headers["X-Trace-Id"]
    assert first != second


def test_request_id_writes_structured_access_log(caplog):
    caplog.set_level(logging.INFO, logger="access")
    client = TestClient(_request_id_app())
    resp = client.get("/ping")

    records = [r for r in caplog.records if r.name == "access"]
    assert len(records) == 1
    entry = json.loads(records[0].getMessage())
    assert entry == {
        "trace_id": resp.headers["X-Trace-Id"],
        "method": "GET",
        "path": "/ping",
        "status_code": 200,
        "latency_ms": entry["latency_ms"],
    }
    assert isinstance(entry["latency_ms"], int)


# --------------------------------------------------------------------------
# middleware/error_handler.py
# --------------------------------------------------------------------------


class _Item(BaseModel):
    count: int

    @field_validator("count")
    @classmethod
    def _count_must_be_positive(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("count 必须为正数")
        return value


def _error_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(RequestIDMiddleware)
    setup_exception_handlers(app)

    @app.get("/http-error")
    async def http_error():
        raise HTTPException(status_code=401, detail="token 无效", headers={"WWW-Authenticate": "Bearer"})

    @app.get("/app-error")
    async def app_error():
        raise PermissionException("不能读别人的文档")

    @app.get("/items")
    async def items(count: int = Query(...)):
        return {"count": count}

    @app.post("/items")
    async def create_item(item: _Item):
        return item.model_dump()

    @app.get("/boom")
    async def boom():
        raise RuntimeError("数据库连接串不应该出现在响应里")

    return app


def test_http_exception_envelope_and_headers():
    client = TestClient(_error_app())
    resp = client.get("/http-error")

    assert resp.status_code == 401
    assert resp.json() == {
        "code": 401,
        "message": "token 无效",
        "trace_id": resp.headers["X-Trace-Id"],
    }
    # 401 必须保留 WWW-Authenticate，否则 Swagger/OAuth2 客户端拿不到认证方案
    assert resp.headers["WWW-Authenticate"] == "Bearer"


def test_app_exception_envelope():
    client = TestClient(_error_app())
    resp = client.get("/app-error")

    assert resp.status_code == 403
    assert resp.json() == {
        "code": 403,
        "message": "不能读别人的文档",
        "trace_id": resp.headers["X-Trace-Id"],
    }


def test_validation_error_envelope():
    client = TestClient(_error_app())
    resp = client.get("/items")  # 缺 count

    assert resp.status_code == 422
    body = resp.json()
    assert body["code"] == 422
    assert body["message"] == "请求参数错误"
    assert body["trace_id"] == resp.headers["X-Trace-Id"]
    assert body["detail"][0]["loc"] == ["query", "count"]


def test_validation_error_with_value_error_ctx_is_json_serializable():
    """pydantic 的 ctx.error 是异常对象，直接塞进 JSONResponse 会 500。"""
    client = TestClient(_error_app())
    resp = client.post("/items", json={"count": -1})

    assert resp.status_code == 422
    body = resp.json()
    assert body["code"] == 422
    assert body["detail"][0]["loc"] == ["body", "count"]
    assert "count 必须为正数" in body["detail"][0]["ctx"]["error"]


def test_unhandled_exception_returns_500_with_trace_id():
    client = TestClient(_error_app(), raise_server_exceptions=False)
    resp = client.get("/boom")

    assert resp.status_code == 500
    assert resp.json() == {
        "code": 500,
        # 文案改中文：原先直接返回英文 "Internal Server Error"，
        # 用户看不懂发生了什么，也不知道可以凭 trace_id 找日志
        "message": "服务器内部错误，请稍后重试（可凭 trace_id 查日志）",
        "trace_id": resp.headers["X-Trace-Id"],
    }
    assert "数据库连接串" not in resp.text  # 异常细节只进日志，不进响应


# --------------------------------------------------------------------------
# middleware/rate_limit.py —— 限流标识/额度的解析（纯函数，不碰 Redis）
# --------------------------------------------------------------------------

SECRET = "test-secret"


def _token(sub: str, secret: str = SECRET) -> str:
    from jose import jwt

    return jwt.encode({"sub": sub, "exp": 4102444800}, secret, algorithm="HS256")


def test_login_is_limited_per_ip():
    assert resolve_rate_limit("/api/auth/login", "1.2.3.4", "", secret_key=SECRET) == ("1.2.3.4", 20)


def test_anonymous_api_is_limited_per_ip():
    assert resolve_rate_limit("/api/documents", "1.2.3.4", "", secret_key=SECRET) == ("1.2.3.4", 30)


def test_logged_in_api_is_limited_per_user():
    identifier, limit = resolve_rate_limit(
        "/api/documents", "1.2.3.4", f"Bearer {_token('alice')}", secret_key=SECRET
    )
    assert (identifier, limit) == ("alice", 60)


def test_forged_token_falls_back_to_ip_limit():
    """签名不对的 token 不能换来更宽的额度。"""
    forged = _token("alice", secret="attacker-secret")
    assert resolve_rate_limit("/api/documents", "1.2.3.4", f"Bearer {forged}", secret_key=SECRET) == (
        "1.2.3.4",
        30,
    )


def test_malformed_authorization_header_falls_back_to_ip_limit():
    for header in ("Bearer", "Bearer ", "Basic dXNlcjpwYXNz", "Bearer not-a-jwt"):
        assert resolve_rate_limit("/api/documents", "1.2.3.4", header, secret_key=SECRET) == (
            "1.2.3.4",
            30,
        )


def test_login_route_ignores_valid_token():
    """登录接口按 IP 计（防撞库），带 token 也不该放宽到 60。"""
    assert resolve_rate_limit(
        "/api/auth/login", "1.2.3.4", f"Bearer {_token('alice')}", secret_key=SECRET
    ) == ("1.2.3.4", 20)


# --------------------------------------------------------------------------
# middleware/rate_limit.py —— 超限行为（假 Redis，不依赖外部服务）
# --------------------------------------------------------------------------


class _FakeRedis:
    """只实现限流用到的两个命令，语义对齐 redis-py。"""

    def __init__(self):
        self.counters: dict[str, int] = {}
        self.expires: dict[str, int] = {}

    async def incr(self, key: str) -> int:
        self.counters[key] = self.counters.get(key, 0) + 1
        return self.counters[key]

    async def expire(self, key: str, ttl: int) -> bool:
        self.expires[key] = ttl
        return True


@pytest.fixture
def fake_redis(monkeypatch) -> _FakeRedis:
    from middleware import rate_limit as rate_limit_module
    from storage import redis_client as redis_module

    fake = _FakeRedis()
    monkeypatch.setattr(redis_module, "redis_client", fake)
    # 钉死窗口号，免得测试刚好跨分钟边界导致计数被重置
    monkeypatch.setattr(rate_limit_module, "_current_window", lambda: 12345)
    return fake


def _rate_app() -> FastAPI:
    from middleware.rate_limit import RateLimitMiddleware

    app = FastAPI()
    app.add_middleware(RateLimitMiddleware)
    app.add_middleware(RequestIDMiddleware)
    setup_exception_handlers(app)

    @app.post("/api/auth/login")
    async def login():
        return {"ok": True}

    @app.get("/api/documents")
    async def documents():
        return {"ok": True}

    @app.get("/api/health")
    async def health_check():
        return {"status": "healthy"}

    @app.get("/health")
    async def health():
        return {"ok": True}

    return app


def test_login_rate_limit_returns_429_after_20_per_minute(fake_redis):
    client = TestClient(_rate_app())

    for _ in range(20):
        assert client.post("/api/auth/login").status_code == 200

    resp = client.post("/api/auth/login")
    assert resp.status_code == 429
    assert resp.json() == {
        "code": 429,
        "message": "请求过于频繁",
        "trace_id": resp.headers["X-Trace-Id"],
    }
    assert fake_redis.counters == {"rate:testclient:12345": 21}
    assert set(fake_redis.expires.values()) == {keys.RATE_TTL}


def test_anonymous_rate_limit_returns_429_after_30_per_minute(fake_redis):
    client = TestClient(_rate_app())

    for _ in range(30):
        assert client.get("/api/documents").status_code == 200
    assert client.get("/api/documents").status_code == 429


def test_non_api_paths_are_not_rate_limited(fake_redis):
    client = TestClient(_rate_app())

    for _ in range(50):
        assert client.get("/health").status_code == 200
    assert fake_redis.counters == {}


def test_health_check_is_exempt_from_rate_limit(fake_redis):
    """探针高频打健康检查也不能被限流：429 会被部署平台当成「服务不健康」。"""
    client = TestClient(_rate_app())

    for _ in range(100):
        assert client.get("/api/health").status_code == 200

    # 白名单路径不产生计数；其它 /api/ 接口照常计数
    assert fake_redis.counters == {}
    assert client.get("/api/documents").status_code == 200
    assert fake_redis.counters == {"rate:testclient:12345": 1}


def test_health_check_exemption_tolerates_trailing_slash():
    assert is_exempt_path("/api/health")
    assert is_exempt_path("/api/health/")
    assert not is_exempt_path("/api/healthz")
    assert not is_exempt_path("/api/notebooks")


def test_rate_limit_fails_open_when_redis_is_down(monkeypatch):
    """Redis 挂掉时放行并只记 warning：限流是保护手段，不该演变成全站 5xx。"""
    from storage import redis_client as redis_module

    class _BrokenRedis:
        async def incr(self, key):
            raise ConnectionError("redis down")

        async def expire(self, key, ttl):
            return True

    monkeypatch.setattr(redis_module, "redis_client", _BrokenRedis())
    client = TestClient(_rate_app())

    assert client.get("/api/documents").status_code == 200


# 只依赖内存替身 / 纯函数，不连 PostgreSQL、Redis 或外部 LLM
pytestmark = pytest.mark.unit
