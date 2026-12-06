"""auth 模块单元测试：JWT 签发/校验 + bcrypt 密码哈希 + 请求模型校验。

测试 seam 是纯函数（auth.jwt / auth.password），不需要 PostgreSQL / Redis。

运行：
    cd backend
    .venv\\Scripts\\python.exe -m pytest tests/test_auth.py -v
"""
import asyncio
import os
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

# 后端以 backend/ 为 import 根（仓库内统一用 `from config import ...`），
# config.py 的 env_file=".env" 又相对当前工作目录，所以无论从仓库根还是
# backend/ 发起 pytest，这里都把 sys.path 和 cwd 都对齐到 backend/。
BACKEND_ROOT = Path(__file__).resolve().parents[1]
os.chdir(BACKEND_ROOT)
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import pytest
from jose import JWTError, jwt
from pydantic import ValidationError

from modules.auth import BLACKLIST_KEY
from modules.auth import LOGIN_FAIL_KEY
from modules.auth.jwt import ACCESS_TOKEN_EXPIRE_MINUTES, ALGORITHM, REFRESH_TOKEN_EXPIRE_DAYS, create_access_token, create_refresh_token, decode_token, seconds_until_expiry
from modules.auth.password import hash_password, verify_password
from config import get_settings

# ---------------------------------------------------------------- JWT 签发


def test_create_access_token_roundtrip():
    """access token 可解码，且 sub / type / jti 正确。"""
    token, jti = create_access_token("alice")

    payload = decode_token(token)

    assert payload["sub"] == "alice"
    assert payload["type"] == "access"
    assert payload["jti"] == jti
    assert jti  # 非空，黑名单以它为键


def test_create_access_token_expiry_window():
    """access token 有效期约等于 ACCESS_TOKEN_EXPIRE_MINUTES。"""
    token, _ = create_access_token("alice")

    ttl = seconds_until_expiry(decode_token(token))

    assert 0 < ttl <= ACCESS_TOKEN_EXPIRE_MINUTES * 60


def test_create_access_token_unique_jti():
    """同一用户连续签发的 token 必须拿到不同 jti，否则黑名单会误杀。"""
    _, first = create_access_token("alice")
    _, second = create_access_token("alice")

    assert first != second


def test_create_refresh_token_roundtrip():
    """refresh token 可解码，type 为 refresh，有效期长于 access token。"""
    token, jti = create_refresh_token("bob")

    payload = decode_token(token)

    assert payload["sub"] == "bob"
    assert payload["type"] == "refresh"
    assert payload["jti"] == jti
    ttl = seconds_until_expiry(payload)
    assert 0 < ttl <= REFRESH_TOKEN_EXPIRE_DAYS * 24 * 3600
    assert ttl > ACCESS_TOKEN_EXPIRE_MINUTES * 60


# ---------------------------------------------------------------- JWT 校验


def test_decode_token_rejects_tampered_token():
    """篡改签名部分必须抛 JWTError。"""
    token, _ = create_access_token("alice")
    forged = token[:-4] + ("aaaa" if not token.endswith("aaaa") else "bbbb")

    with pytest.raises(JWTError):
        decode_token(forged)


def test_decode_token_rejects_foreign_signature():
    """用其他密钥签的 token 不能通过校验。"""
    now = datetime.now(timezone.utc)
    token = jwt.encode(
        {"sub": "alice", "type": "access", "jti": "x", "exp": now + timedelta(minutes=5)},
        "another-secret",
        algorithm=ALGORITHM,
    )

    with pytest.raises(JWTError):
        decode_token(token)


def test_decode_token_rejects_expired_token():
    """过期 token 必须抛 JWTError（logout 依赖 exp 计算黑名单 TTL）。"""
    token = jwt.encode(
        {
            "sub": "alice",
            "type": "access",
            "jti": "x",
            "exp": datetime.now(timezone.utc) - timedelta(seconds=1),
        },
        get_settings().secret_key,
        algorithm=ALGORITHM,
    )

    with pytest.raises(JWTError):
        decode_token(token)


def test_seconds_until_expiry_never_negative():
    """已过期 payload 的剩余秒数取 0，避免把负数当 Redis TTL。"""
    assert seconds_until_expiry({"exp": datetime.now(timezone.utc) - timedelta(hours=1)}) == 0
    assert seconds_until_expiry({"exp": datetime.now(timezone.utc).timestamp() - 1}) == 0


def test_seconds_until_expiry_handles_missing_exp():
    """缺 exp 时退化为 0，不能抛异常把 logout 打成 500。"""
    assert seconds_until_expiry({"sub": "alice"}) == 0


# ------------------------------------------------------------- 密码哈希


def test_hash_and_verify_password_roundtrip():
    """hash_password 产出 bcrypt 哈希，verify_password 正向通过。"""
    hashed = hash_password("correct horse battery")

    assert hashed.startswith("$2b$")
    assert hashed != "correct horse battery"
    assert verify_password("correct horse battery", hashed) is True


def test_hash_password_is_salted():
    """同一明文两次哈希结果不同，但都能校验通过。"""
    first = hash_password("same-password")
    second = hash_password("same-password")

    assert first != second
    assert verify_password("same-password", first) is True
    assert verify_password("same-password", second) is True


def test_verify_password_returns_false_for_wrong_password():
    """密码错误返回 False 而不是抛异常。"""
    hashed = hash_password("right-password")

    assert verify_password("wrong-password", hashed) is False


def test_verify_password_returns_false_for_malformed_hash():
    """库里的哈希损坏时登录应报 401，不能抛 500。"""
    assert verify_password("whatever", "not-a-bcrypt-hash") is False
    assert verify_password("whatever", "") is False


def test_hash_password_rejects_over_72_bytes():
    """bcrypt 上限 72 字节：超长明文必须显式拒绝，而不是静默截断。"""
    with pytest.raises(ValueError):
        hash_password("a" * 73)


def test_verify_password_over_72_bytes_is_false():
    """超长明文校验直接判 False，避免 bcrypt 5 抛 ValueError 变成 500。"""
    hashed = hash_password("normal-password")

    assert verify_password("a" * 73, hashed) is False


# ------------------------------------------------------- Redis key 模板


def test_redis_key_templates_interpolate():
    """黑名单 / 登录失败计数 key 是集中模板，能带出 jti 与 username。"""
    assert "abc-123" in BLACKLIST_KEY.format(jti="abc-123")
    assert "alice" in LOGIN_FAIL_KEY.format(username="alice")


# --------------------------------------------------------- 请求模型校验


def test_register_request_accepts_valid_input():
    from modules.auth.api import RegisterRequest

    req = RegisterRequest(username="alice_01", password="12345678")

    assert req.username == "alice_01"


@pytest.mark.parametrize(
    "username",
    ["ab", "a" * 51, "alice!", "al ice", "张三"],
)
def test_register_request_rejects_bad_username(username):
    from modules.auth.api import RegisterRequest

    with pytest.raises(ValidationError):
        RegisterRequest(username=username, password="12345678")


def test_register_request_rejects_short_password():
    from modules.auth.api import RegisterRequest

    with pytest.raises(ValidationError):
        RegisterRequest(username="alice", password="1234567")


def test_register_request_rejects_oversized_password():
    """超过 bcrypt 72 字节的密码在校验层就挡掉（422），不要等到哈希阶段 500。"""
    from modules.auth.api import RegisterRequest

    with pytest.raises(ValidationError):
        RegisterRequest(username="alice", password="a" * 73)


def test_login_lockout_constants():
    """登录失败阈值与锁定时长固定为 5 次 / 15 分钟。"""
    from modules.auth.api import LOCKOUT_SECONDS, MAX_LOGIN_FAIL

    assert MAX_LOGIN_FAIL == 5
    assert LOCKOUT_SECONDS == 15 * 60


# ------------------------------------------------- 路由级：黑名单 / 锁定逻辑
#
# 这些用例不连 PostgreSQL / Redis：用内存假对象替换 api.auth.get_redis 与
# api.auth.get_session，直接调用路由协程，验证登出吊销、刷新拦截和登录锁定。


class FakeRedis:
    """够用的内存 Redis：字符串值 + TTL 记录。"""

    def __init__(self):
        self.values: dict[str, str] = {}
        self.ttls: dict[str, int | None] = {}

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value, ex=None):
        self.values[key] = value
        self.ttls[key] = ex
        return True

    async def delete(self, key):
        self.values.pop(key, None)
        self.ttls.pop(key, None)
        return 1

    async def exists(self, key):
        return 1 if key in self.values else 0

    async def incr(self, key):
        self.values[key] = str(int(self.values.get(key, 0)) + 1)
        return int(self.values[key])

    async def expire(self, key, ttl):
        self.ttls[key] = ttl
        return True

    def pipeline(self, transaction=False):
        return FakePipeline(self)


class FakePipeline:
    """模拟 redis.asyncio 的 pipeline 上下文管理器。"""

    def __init__(self, redis: FakeRedis):
        self.redis = redis
        self.ops: list[tuple[str, tuple, dict]] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False

    def incr(self, *args, **kwargs):
        self.ops.append(("incr", args, kwargs))
        return self

    def expire(self, *args, **kwargs):
        self.ops.append(("expire", args, kwargs))
        return self

    async def execute(self):
        results = [await getattr(self.redis, name)(*args, **kwargs) for name, args, kwargs in self.ops]
        self.ops.clear()
        return results


class FakeUser:
    def __init__(self, username, hashed_password, is_active=True):
        self.username = username
        self.hashed_password = hashed_password
        self.is_active = is_active


class FakeResult:
    def __init__(self, user):
        self._user = user

    def scalar_one_or_none(self):
        return self._user


class FakeSession:
    """按 select(User).where(User.username == X) 的绑定参数查内存用户表。"""

    def __init__(self, users: dict[str, FakeUser]):
        self.users = users
        self.added: list[FakeUser] = []

    async def execute(self, statement):
        params = statement.compile().params
        username = next(v for k, v in params.items() if k.startswith("username"))
        return FakeResult(self.users.get(username))

    def add(self, user):
        self.added.append(user)
        self.users[user.username] = user

    async def commit(self):
        return None


def _patch(monkeypatch, *, redis: FakeRedis, users: dict[str, FakeUser] | None = None):
    from modules.auth import api as api_auth

    async def fake_get_redis():
        return redis

    @asynccontextmanager
    async def fake_get_session():
        yield FakeSession(users if users is not None else {})

    monkeypatch.setattr(api_auth, "get_redis", fake_get_redis)
    monkeypatch.setattr(api_auth, "get_session", fake_get_session)
    return api_auth


def test_logout_blacklists_access_and_refresh_with_remaining_ttl(monkeypatch):
    """登出后 access 与 refresh 的 jti 都进黑名单，TTL 等于各自剩余有效期。"""
    redis = FakeRedis()
    api_auth = _patch(monkeypatch, redis=redis)

    access_token, access_jti = create_access_token("alice")
    refresh_token, refresh_jti = create_refresh_token("alice")
    claims = decode_token(access_token)

    asyncio.run(
        api_auth.logout(
            api_auth.RefreshRequest(refresh_token=refresh_token),
            claims=claims,
            current_user="alice",
        )
    )

    assert api_auth.BLACKLIST_KEY.format(jti=access_jti) in redis.values
    assert api_auth.BLACKLIST_KEY.format(jti=refresh_jti) in redis.values
    access_ttl = redis.ttls[api_auth.BLACKLIST_KEY.format(jti=access_jti)]
    refresh_ttl = redis.ttls[api_auth.BLACKLIST_KEY.format(jti=refresh_jti)]
    assert 0 < access_ttl <= ACCESS_TOKEN_EXPIRE_MINUTES * 60
    assert access_ttl < refresh_ttl <= REFRESH_TOKEN_EXPIRE_DAYS * 24 * 3600


def test_logout_does_not_blacklist_other_users_refresh_token(monkeypatch):
    """不能拿别人的 refresh token 做越权吊销。"""
    redis = FakeRedis()
    api_auth = _patch(monkeypatch, redis=redis)

    access_token, _ = create_access_token("alice")
    mallory_refresh, mallory_refresh_jti = create_refresh_token("mallory")

    asyncio.run(
        api_auth.logout(
            api_auth.RefreshRequest(refresh_token=mallory_refresh),
            claims=decode_token(access_token),
            current_user="alice",
        )
    )

    assert not api_auth.BLACKLIST_KEY.format(jti=mallory_refresh_jti) in redis.values


def test_logout_is_idempotent_for_invalid_refresh_token(monkeypatch):
    """refresh token 无效时仍是成功的登出：access 被吊销，且不抛异常。"""
    redis = FakeRedis()
    api_auth = _patch(monkeypatch, redis=redis)

    access_token, access_jti = create_access_token("alice")

    result = asyncio.run(
        api_auth.logout(
            api_auth.RefreshRequest(refresh_token="not-a-jwt"),
            claims=decode_token(access_token),
            current_user="alice",
        )
    )

    assert result is None
    assert api_auth.BLACKLIST_KEY.format(jti=access_jti) in redis.values


def test_refresh_rejects_blacklisted_refresh_token(monkeypatch):
    """已被登出吊销的 refresh token 不能再换发新 token。"""
    from fastapi import HTTPException

    redis = FakeRedis()
    api_auth = _patch(monkeypatch, redis=redis, users={"alice": FakeUser("alice", "x")})
    refresh_token, refresh_jti = create_refresh_token("alice")
    redis.values[api_auth.BLACKLIST_KEY.format(jti=refresh_jti)] = "1"

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(api_auth.refresh_access_token(api_auth.RefreshRequest(refresh_token=refresh_token)))

    assert exc_info.value.status_code == 401
    assert exc_info.value.detail == "Token revoked"


def test_refresh_rejects_access_token(monkeypatch):
    """access token 不能当 refresh token 用。"""
    from fastapi import HTTPException

    api_auth = _patch(monkeypatch, redis=FakeRedis())
    access_token, _ = create_access_token("alice")

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(api_auth.refresh_access_token(api_auth.RefreshRequest(refresh_token=access_token)))

    assert exc_info.value.status_code == 401
    assert exc_info.value.detail == "Wrong token type"


def test_refresh_returns_new_token_pair(monkeypatch):
    """正常刷新返回新的 access/refresh，且 sub 不变。"""
    api_auth = _patch(
        monkeypatch,
        redis=FakeRedis(),
        users={"alice": FakeUser("alice", "x")},
    )
    refresh_token, _ = create_refresh_token("alice")

    tokens = asyncio.run(api_auth.refresh_access_token(api_auth.RefreshRequest(refresh_token=refresh_token)))

    assert decode_token(tokens.access_token)["sub"] == "alice"
    assert decode_token(tokens.refresh_token)["sub"] == "alice"
    assert tokens.token_type == "bearer"


def test_login_returns_429_when_locked_out(monkeypatch):
    """失败次数达到阈值后直接 429，不再查库比对密码。"""
    from fastapi import HTTPException

    redis = FakeRedis()
    api_auth = _patch(monkeypatch, redis=redis)

    fail_key = api_auth.LOGIN_FAIL_KEY.format(username="alice")
    redis.values[fail_key] = str(api_auth.MAX_LOGIN_FAIL)

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(api_auth.login(api_auth.LoginRequest(username="alice", password="whatever")))

    assert exc_info.value.status_code == 429


def test_login_wrong_password_increments_counter_with_ttl(monkeypatch):
    """密码错误：计数 +1 且带 15 分钟 TTL，返回 401。"""
    from fastapi import HTTPException

    redis = FakeRedis()
    api_auth = _patch(
        monkeypatch,
        redis=redis,
        users={"alice": FakeUser("alice", hash_password("right-password"))},
    )
    fail_key = api_auth.LOGIN_FAIL_KEY.format(username="alice")

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(api_auth.login(api_auth.LoginRequest(username="alice", password="wrong-password")))

    assert exc_info.value.status_code == 401
    assert redis.values[fail_key] == "1"
    assert redis.ttls[fail_key] == 15 * 60


def test_login_success_clears_counter(monkeypatch):
    """登录成功清空失败计数并签发 token。"""
    redis = FakeRedis()
    api_auth = _patch(
        monkeypatch,
        redis=redis,
        users={"alice": FakeUser("alice", hash_password("right-password"))},
    )
    fail_key = api_auth.LOGIN_FAIL_KEY.format(username="alice")
    redis.values[fail_key] = "3"

    tokens = asyncio.run(api_auth.login(api_auth.LoginRequest(username="alice", password="right-password")))

    assert fail_key not in redis.values
    assert decode_token(tokens.access_token)["type"] == "access"


def test_login_rejects_inactive_user(monkeypatch):
    """停用账号不能登录（即使密码正确）。"""
    from fastapi import HTTPException

    redis = FakeRedis()
    api_auth = _patch(
        monkeypatch,
        redis=redis,
        users={"alice": FakeUser("alice", hash_password("right-password"), is_active=False)},
    )

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(api_auth.login(api_auth.LoginRequest(username="alice", password="right-password")))

    assert exc_info.value.status_code == 401


def test_login_rejects_unknown_user_and_counts_failure(monkeypatch):
    """不存在的用户同样是 401 + 计数（配合 dummy 校验抹平耗时差）。"""
    from fastapi import HTTPException

    redis = FakeRedis()
    api_auth = _patch(monkeypatch, redis=redis, users={})
    fail_key = api_auth.LOGIN_FAIL_KEY.format(username="nobody")

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(api_auth.login(api_auth.LoginRequest(username="nobody", password="whatever1")))

    assert exc_info.value.status_code == 401
    assert redis.values[fail_key] == "1"


def test_router_wiring():
    """/auth 路由挂在 /auth 前缀下，logout 返回 204。"""
    from modules.auth.api import router

    routes = {(route.path, tuple(sorted(route.methods))) for route in router.routes}

    assert ("/auth/register", ("POST",)) in routes
    assert ("/auth/login", ("POST",)) in routes
    assert ("/auth/logout", ("POST",)) in routes
    assert ("/auth/refresh", ("POST",)) in routes
    assert router.prefix == "/auth"
    logout_route = next(r for r in router.routes if r.path == "/auth/logout")
    assert logout_route.status_code == 204


def test_user_table_registered_with_unique_username():
    """users 表进了 Base.metadata，username 唯一。

    旧 sessions 表已随 ADR-001 删除（对话历史改由 messages 承载，会话层
    也已并进 notebooks），所以这里不再断言它存在。
    """
    from storage.models import Base

    assert "users" in Base.metadata.tables
    assert "sessions" not in Base.metadata.tables
    assert Base.metadata.tables["users"].c.username.unique is True


# 只依赖内存替身 / 纯函数，不连 PostgreSQL、Redis 或外部 LLM
pytestmark = pytest.mark.unit
