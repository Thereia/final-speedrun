import asyncio
import os
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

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



def test_create_access_token_roundtrip():
    token, jti = create_access_token("alice")

    payload = decode_token(token)

    assert payload["sub"] == "alice"
    assert payload["type"] == "access"
    assert payload["jti"] == jti
    assert jti


def test_create_access_token_expiry_window():
    token, _ = create_access_token("alice")

    ttl = seconds_until_expiry(decode_token(token))

    assert 0 < ttl <= ACCESS_TOKEN_EXPIRE_MINUTES * 60


def test_create_access_token_unique_jti():
    _, first = create_access_token("alice")
    _, second = create_access_token("alice")

    assert first != second


def test_create_refresh_token_roundtrip():
    token, jti = create_refresh_token("bob")

    payload = decode_token(token)

    assert payload["sub"] == "bob"
    assert payload["type"] == "refresh"
    assert payload["jti"] == jti
    ttl = seconds_until_expiry(payload)
    assert 0 < ttl <= REFRESH_TOKEN_EXPIRE_DAYS * 24 * 3600
    assert ttl > ACCESS_TOKEN_EXPIRE_MINUTES * 60




def test_decode_token_rejects_tampered_token():
    token, _ = create_access_token("alice")
    forged = token[:-4] + ("aaaa" if not token.endswith("aaaa") else "bbbb")

    with pytest.raises(JWTError):
        decode_token(forged)


def test_decode_token_rejects_foreign_signature():
    now = datetime.now(timezone.utc)
    token = jwt.encode(
        {"sub": "alice", "type": "access", "jti": "x", "exp": now + timedelta(minutes=5)},
        "another-secret",
        algorithm=ALGORITHM,
    )

    with pytest.raises(JWTError):
        decode_token(token)


def test_decode_token_rejects_expired_token():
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
    assert seconds_until_expiry({"exp": datetime.now(timezone.utc) - timedelta(hours=1)}) == 0
    assert seconds_until_expiry({"exp": datetime.now(timezone.utc).timestamp() - 1}) == 0


def test_seconds_until_expiry_handles_missing_exp():
    assert seconds_until_expiry({"sub": "alice"}) == 0




def test_hash_and_verify_password_roundtrip():
    hashed = hash_password("correct horse battery")

    assert hashed.startswith("$2b$")
    assert hashed != "correct horse battery"
    assert verify_password("correct horse battery", hashed) is True


def test_hash_password_is_salted():
    first = hash_password("same-password")
    second = hash_password("same-password")

    assert first != second
    assert verify_password("same-password", first) is True
    assert verify_password("same-password", second) is True


def test_verify_password_returns_false_for_wrong_password():
    hashed = hash_password("right-password")

    assert verify_password("wrong-password", hashed) is False


def test_verify_password_returns_false_for_malformed_hash():
    assert verify_password("whatever", "not-a-bcrypt-hash") is False
    assert verify_password("whatever", "") is False


def test_hash_password_rejects_over_72_bytes():
    with pytest.raises(ValueError):
        hash_password("a" * 73)


def test_verify_password_over_72_bytes_is_false():
    hashed = hash_password("normal-password")

    assert verify_password("a" * 73, hashed) is False




def test_redis_key_templates_interpolate():
    assert "abc-123" in BLACKLIST_KEY.format(jti="abc-123")
    assert "alice" in LOGIN_FAIL_KEY.format(username="alice")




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
    from modules.auth.api import RegisterRequest

    with pytest.raises(ValidationError):
        RegisterRequest(username="alice", password="a" * 73)


def test_login_lockout_constants():
    from modules.auth.api import LOCKOUT_SECONDS, MAX_LOGIN_FAIL

    assert MAX_LOGIN_FAIL == 5
    assert LOCKOUT_SECONDS == 15 * 60




class FakeRedis:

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
    from fastapi import HTTPException

    api_auth = _patch(monkeypatch, redis=FakeRedis())
    access_token, _ = create_access_token("alice")

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(api_auth.refresh_access_token(api_auth.RefreshRequest(refresh_token=access_token)))

    assert exc_info.value.status_code == 401
    assert exc_info.value.detail == "Wrong token type"


def test_refresh_returns_new_token_pair(monkeypatch):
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
    from fastapi import HTTPException

    redis = FakeRedis()
    api_auth = _patch(monkeypatch, redis=redis)

    fail_key = api_auth.LOGIN_FAIL_KEY.format(username="alice")
    redis.values[fail_key] = str(api_auth.MAX_LOGIN_FAIL)

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(api_auth.login(api_auth.LoginRequest(username="alice", password="whatever")))

    assert exc_info.value.status_code == 429


def test_login_wrong_password_increments_counter_with_ttl(monkeypatch):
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
    from fastapi import HTTPException

    redis = FakeRedis()
    api_auth = _patch(monkeypatch, redis=redis, users={})
    fail_key = api_auth.LOGIN_FAIL_KEY.format(username="nobody")

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(api_auth.login(api_auth.LoginRequest(username="nobody", password="whatever1")))

    assert exc_info.value.status_code == 401
    assert redis.values[fail_key] == "1"


def test_router_wiring():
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
    from storage.models import Base

    assert "users" in Base.metadata.tables
    assert "sessions" not in Base.metadata.tables
    assert Base.metadata.tables["users"].c.username.unique is True


pytestmark = pytest.mark.unit
