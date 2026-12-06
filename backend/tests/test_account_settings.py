"""账号设置：改密码 / 注销账号。

按契约打真实 PostgreSQL 与真实 Redis：
- 密码哈希、级联删除、按 username 隔离这些语义只能靠真实库验证；
- pwd_changed / deleted_user 标记的写入、TTL 与清除也要看真实 Redis。
任一服务不可达时整个模块 skip（与 tests/test_chat_history_db.py 的约定一致）。

路由层的 get_session / account_service 通过 monkeypatch 换成 make_db 的
NullPool 工厂，避免进程级连接池跨事件循环复用（同样见 test_chat_history_db）。

运行：
    cd backend
    .venv\\Scripts\\python.exe -m pytest tests/test_account_settings.py -v
"""

import os
import socket
import sys
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
os.chdir(BACKEND_ROOT)
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import pytest
import redis.asyncio as aioredis
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

import modules.auth.api as api_auth
from cache.keys import (
    DELETED_USER_KEY,
    LOGIN_FAIL_KEY,
    PASSWORD_CHANGED_KEY,
    PREFS_KEY,
)
from config import get_settings
from main import app
from middleware import rate_limit as rate_limit_module
from modules.auth.account import AccountService
from modules.notebook.service import FILE_STORE_DIR
from storage.models import (
    Chunk,
    DocumentFile,
    GenerationRun,
    Message,
    Notebook,
    NotebookFile,
    PreferenceDoc,
    PreferenceReviewState,
)

from notebook_test_utils import (
    cleanup_user,
    db_available,
    execute,
    make_db,
    unique_user,
)

DEFAULT_PASSWORD = "origin-pass-123"
NEW_PASSWORD = "new-pass-45678"


def _redis_available() -> bool:
    """真实 Redis 是否可达（连接超时 1s；模块本来就按「真实服务」设计）。"""
    try:
        from sqlalchemy.engine import make_url

        url = make_url(get_settings().redis_url)
        with socket.create_connection(
            (url.host or "localhost", url.port or 6379), timeout=1
        ):
            return True
    except Exception:
        return False


def requires_infra(test):
    """真实服务用例：打 integration 标记，并在依赖不可达时跳过。"""
    return pytest.mark.integration(
        pytest.mark.skipif(
    not db_available() or not _redis_available(),
    reason="需要真实 PostgreSQL + Redis（任一不可达时跳过）",
        )(test)
    )


class Env:
    def __init__(self, client: AsyncClient, db, redis) -> None:
        self.client = client
        self.db = db
        self.redis = redis
        self.users: list[str] = []


async def _purge(env: Env, username: str) -> None:
    """删掉测试用户在所有表里的残留，以及它名下的 Redis key。"""
    await cleanup_user(env.db, username)
    await execute(
        env.db, "DELETE FROM preference_review_state WHERE user_id = :uid", {"uid": username}
    )
    await execute(
        env.db, "DELETE FROM preference_docs WHERE user_id = :uid", {"uid": username}
    )
    await execute(env.db, "DELETE FROM users WHERE username = :uid", {"uid": username})
    await env.redis.delete(
        PREFS_KEY.format(user_id=username),
        LOGIN_FAIL_KEY.format(username=username),
        PASSWORD_CHANGED_KEY.format(username=username),
        DELETED_USER_KEY.format(username=username),
    )


@asynccontextmanager
async def account_env(monkeypatch):
    """真实 PG + 真实 Redis 下的 API 客户端。

    限流中间件在这里替成固定大额度：本模块验证的是账号失效语义，
    不是限流；否则同一 IP 连续 register/login 会撞上 20/30 次每分钟的阈值，
    测试就变成「跑得够快才绿」。
    """
    redis = aioredis.from_url(get_settings().redis_url, decode_responses=True)
    await redis.ping()

    monkeypatch.setattr(
        rate_limit_module,
        "resolve_rate_limit",
        lambda *args, **kwargs: ("t_account_settings", 1_000_000),
    )

    from storage import redis_client as redis_module

    monkeypatch.setattr(redis_module, "redis_client", redis)

    async with make_db() as db:
        monkeypatch.setattr(api_auth, "get_session", db)
        monkeypatch.setattr(
            api_auth, "account_service", AccountService(session_factory=db)
        )

        transport = ASGITransport(app=app)
        try:
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                env = Env(client=client, db=db, redis=redis)
                try:
                    yield env
                finally:
                    for username in env.users:
                        await _purge(env, username)
        finally:
            await redis.aclose()


# --------------------------------------------------------------------------
# 小工具
# --------------------------------------------------------------------------


def _auth(access_token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {access_token}"}


def _remember(env: Env, username: str) -> None:
    if username not in env.users:
        env.users.append(username)


async def register_user(
    env: Env, password: str = DEFAULT_PASSWORD
) -> tuple[str, dict]:
    username = unique_user("t_acct")
    resp = await env.client.post(
        "/api/auth/register", json={"username": username, "password": password}
    )
    assert resp.status_code == 201, resp.text
    _remember(env, username)
    return username, resp.json()


async def login(env: Env, username: str, password: str = DEFAULT_PASSWORD):
    return await env.client.post(
        "/api/auth/login", json={"username": username, "password": password}
    )


async def delete_account(
    env: Env, access_token: str, password: str = DEFAULT_PASSWORD
):
    """httpx 的 AsyncClient.delete 不接受 json，DELETE 带 body 要走 request。"""
    return await env.client.request(
        "DELETE",
        "/api/auth/account",
        json={"password": password},
        headers=_auth(access_token),
    )


async def seed_user_data(env: Env, username: str) -> None:
    """给用户铺齐 notebook / file / chunk / message / generation_run / 偏好两表。"""
    now = datetime.utcnow()
    notebook_id = uuid.uuid4()
    file_id = uuid.uuid4()

    async with env.db() as session:
        session.add(
            Notebook(
                id=notebook_id,
                user_id=username,
                title="账号删除测试",
                created_at=now,
                updated_at=now,
            )
        )
        await session.flush()
        session.add(
            DocumentFile(
                id=file_id,
                user_id=username,
                sha256=uuid.uuid4().hex * 2,
                original_filename="讲义.pdf",
                doc_type="pdf",
                file_path=str(FILE_STORE_DIR / f"{file_id}.pdf"),
                size=1,
                created_at=now,
            )
        )
        await session.flush()
        session.add(
            Chunk(
                id=uuid.uuid4(),
                file_id=file_id,
                chunk_index=0,
                content="时间片轮转",
                embedding=[0.01] * 2048,
                page_number=1,
                created_at=now,
            )
        )
        session.add(
            NotebookFile(
                id=uuid.uuid4(),
                notebook_id=notebook_id,
                file_id=file_id,
                display_name="讲义.pdf",
                added_at=now,
            )
        )
        # 会话层已合并：消息与运行记录直接挂 notebook_id
        message_id = uuid.uuid4()
        session.add(
            Message(
                id=message_id,
                notebook_id=notebook_id,
                role="user",
                content="问一句",
                created_at=now,
            )
        )
        session.add(
            GenerationRun(
                id=uuid.uuid4(),
                notebook_id=notebook_id,
                status="completed",
                created_at=now,
            )
        )
        # 偏好：整份 Markdown + 复盘游标（user_id 存 username，不是 users.id）
        session.add(
            PreferenceDoc(
                user_id=username,
                content="- 账号测试偏好",
                version=1,
                updated_at=datetime.now(timezone.utc),
            )
        )
        session.add(
            PreferenceReviewState(
                user_id=username,
                notebook_id=notebook_id,
                reviewed_through_message_id=message_id,
                reviewed_through_created_at=datetime.now(timezone.utc),
                updated_at=datetime.now(timezone.utc),
            )
        )


async def counts_for(env: Env, username: str) -> dict[str, int]:
    """该用户名下各表的行数；只按 username 过滤，能直接看出跨账号污染。"""
    sql = text(
        "SELECT "
        " (SELECT COUNT(*) FROM notebooks WHERE user_id = :uid) AS notebooks, "
        " (SELECT COUNT(*) FROM files WHERE user_id = :uid) AS files, "
        " (SELECT COUNT(*) FROM chunks WHERE file_id IN "
        "   (SELECT id FROM files WHERE user_id = :uid)) AS chunks, "
        " (SELECT COUNT(*) FROM messages WHERE notebook_id IN "
        "   (SELECT id FROM notebooks WHERE user_id = :uid)) AS messages, "
        " (SELECT COUNT(*) FROM generation_runs WHERE notebook_id IN "
        "   (SELECT id FROM notebooks WHERE user_id = :uid)) AS generation_runs, "
        " (SELECT COUNT(*) FROM notebook_files WHERE notebook_id IN "
        "   (SELECT id FROM notebooks WHERE user_id = :uid)) AS notebook_files, "
        " (SELECT COUNT(*) FROM preference_docs WHERE user_id = :uid) AS preference_docs, "
        " (SELECT COUNT(*) FROM preference_review_state WHERE user_id = :uid) "
        "   AS preference_review_state"
    )
    async with env.db() as session:
        return dict(
            (await session.execute(sql, {"uid": username})).mappings().one()
        )


# --------------------------------------------------------------------------
# 改密码
# --------------------------------------------------------------------------


@requires_infra
@pytest.mark.asyncio
async def test_change_password_rejects_wrong_old_password(monkeypatch):
    async with account_env(monkeypatch) as env:
        username, tokens = await register_user(env)

        resp = await env.client.post(
            "/api/auth/password",
            json={"old_password": "not-my-password", "new_password": NEW_PASSWORD},
            headers=_auth(tokens["access_token"]),
        )

        assert resp.status_code == 400, resp.text
        assert resp.json()["message"] == "密码不正确"
        # 密码没被改：旧密码仍能登录
        assert (await login(env, username)).status_code == 200


@requires_infra
@pytest.mark.asyncio
async def test_change_password_rejects_too_short_and_too_long(monkeypatch):
    async with account_env(monkeypatch) as env:
        username, tokens = await register_user(env)
        headers = _auth(tokens["access_token"])

        too_short = await env.client.post(
            "/api/auth/password",
            json={"old_password": DEFAULT_PASSWORD, "new_password": "short12"},
            headers=headers,
        )
        too_long = await env.client.post(
            "/api/auth/password",
            json={"old_password": DEFAULT_PASSWORD, "new_password": "a" * 73},
            headers=headers,
        )

        # 沿用注册校验：短于 8 位 / 超过 bcrypt 72 字节都在入参层 422
        assert too_short.status_code == 422, too_short.text
        assert too_long.status_code == 422, too_long.text
        assert too_short.json()["code"] == 422
        assert (await login(env, username)).status_code == 200


@requires_infra
@pytest.mark.asyncio
async def test_change_password_updates_login_and_is_204(monkeypatch):
    async with account_env(monkeypatch) as env:
        username, tokens = await register_user(env)

        resp = await env.client.post(
            "/api/auth/password",
            json={"old_password": DEFAULT_PASSWORD, "new_password": NEW_PASSWORD},
            headers=_auth(tokens["access_token"]),
        )

        assert resp.status_code == 204, resp.text
        assert resp.content == b""

        old = await login(env, username, DEFAULT_PASSWORD)
        new = await login(env, username, NEW_PASSWORD)
        assert old.status_code == 401, "旧密码必须失效"
        assert new.status_code == 200, "新密码必须能登录"
        # 改密时刻写进了 Redis，且 TTL 覆盖 refresh token 的 7 天
        key = PASSWORD_CHANGED_KEY.format(username=username)
        assert await env.redis.exists(key) == 1
        ttl = await env.redis.ttl(key)
        assert 0 < ttl <= 7 * 24 * 3600


@requires_infra
@pytest.mark.asyncio
async def test_access_token_issued_before_password_change_is_401(monkeypatch):
    async with account_env(monkeypatch) as env:
        _username, tokens = await register_user(env)
        old_access = tokens["access_token"]

        changed = await env.client.post(
            "/api/auth/password",
            json={"old_password": DEFAULT_PASSWORD, "new_password": NEW_PASSWORD},
            headers=_auth(old_access),
        )
        assert changed.status_code == 204

        resp = await env.client.get("/api/notebooks", headers=_auth(old_access))

        assert resp.status_code == 401, resp.text
        assert resp.json()["message"] == "凭据已失效，请重新登录"


@requires_infra
@pytest.mark.asyncio
async def test_refresh_token_issued_before_password_change_is_401(monkeypatch):
    async with account_env(monkeypatch) as env:
        _username, tokens = await register_user(env)
        old_refresh = tokens["refresh_token"]

        changed = await env.client.post(
            "/api/auth/password",
            json={"old_password": DEFAULT_PASSWORD, "new_password": NEW_PASSWORD},
            headers=_auth(tokens["access_token"]),
        )
        assert changed.status_code == 204

        resp = await env.client.post(
            "/api/auth/refresh", json={"refresh_token": old_refresh}
        )

        assert resp.status_code == 401, resp.text
        assert resp.json()["message"] == "凭据已失效，请重新登录"


# --------------------------------------------------------------------------
# 注销账号
# --------------------------------------------------------------------------


@requires_infra
@pytest.mark.asyncio
async def test_delete_account_rejects_wrong_password(monkeypatch):
    async with account_env(monkeypatch) as env:
        username, tokens = await register_user(env)

        resp = await delete_account(
            env, tokens["access_token"], password="not-my-password"
        )

        assert resp.status_code == 400, resp.text
        assert resp.json()["message"] == "密码不正确"
        # 账号还在，密码没变
        assert (await login(env, username)).status_code == 200


@requires_infra
@pytest.mark.asyncio
async def test_delete_account_removes_login_and_old_access_token(monkeypatch):
    async with account_env(monkeypatch) as env:
        username, tokens = await register_user(env)
        old_access = tokens["access_token"]

        resp = await delete_account(env, old_access)

        assert resp.status_code == 204, resp.text
        assert resp.content == b""

        assert (await login(env, username)).status_code == 401
        after = await env.client.get("/api/notebooks", headers=_auth(old_access))
        assert after.status_code == 401, after.text
        assert after.json()["message"] == "账号不存在"
        # 注销标记存在（同名重注册前，旧 token 一直被拒），TTL 覆盖 refresh 的 7 天
        key = DELETED_USER_KEY.format(username=username)
        assert await env.redis.exists(key) == 1
        ttl = await env.redis.ttl(key)
        assert 0 < ttl <= 7 * 24 * 3600


@requires_infra
@pytest.mark.asyncio
async def test_delete_account_removes_all_user_data(monkeypatch):
    async with account_env(monkeypatch) as env:
        username, tokens = await register_user(env)
        await seed_user_data(env, username)

        before = await counts_for(env, username)
        assert all(
            before[key] > 0
            for key in (
                "notebooks",
                "files",
                "chunks",
                "messages",
                "generation_runs",
                "preference_docs",
                "preference_review_state",
            )
        ), before
        # 偏好缓存与登录失败计数也该随账号一起清掉
        await env.redis.set(PREFS_KEY.format(user_id=username), "cached")
        await env.redis.set(LOGIN_FAIL_KEY.format(username=username), "3")

        resp = await delete_account(env, tokens["access_token"])
        assert resp.status_code == 204, resp.text

        after = await counts_for(env, username)
        assert after == {
            "notebooks": 0,
            "files": 0,
            "chunks": 0,
            "messages": 0,
            "generation_runs": 0,
            "notebook_files": 0,
            "preference_docs": 0,
            "preference_review_state": 0,
        }, after
        assert await env.redis.exists(PREFS_KEY.format(user_id=username)) == 0
        assert await env.redis.exists(LOGIN_FAIL_KEY.format(username=username)) == 0


@requires_infra
@pytest.mark.asyncio
async def test_reregister_same_username_clears_deleted_marker(monkeypatch):
    async with account_env(monkeypatch) as env:
        username, tokens = await register_user(env)

        deleted = await delete_account(env, tokens["access_token"])
        assert deleted.status_code == 204
        assert await env.redis.exists(DELETED_USER_KEY.format(username=username)) == 1

        # 同名重注册：不清 deleted_user，新账号会一登录就 401
        again = await env.client.post(
            "/api/auth/register",
            json={"username": username, "password": NEW_PASSWORD},
        )
        assert again.status_code == 201, again.text
        assert await env.redis.exists(DELETED_USER_KEY.format(username=username)) == 0
        assert (await login(env, username, NEW_PASSWORD)).status_code == 200


@requires_infra
@pytest.mark.asyncio
async def test_delete_account_does_not_touch_another_user(monkeypatch):
    async with account_env(monkeypatch) as env:
        alice, alice_tokens = await register_user(env)
        bob, bob_tokens = await register_user(env)
        await seed_user_data(env, alice)
        await seed_user_data(env, bob)
        bob_before = await counts_for(env, bob)
        assert all(count > 0 for count in bob_before.values())

        resp = await delete_account(env, alice_tokens["access_token"])
        assert resp.status_code == 204, resp.text

        # bob 的数据一行没少
        assert await counts_for(env, bob) == bob_before
        # bob 仍能登录，旧 access token 也仍然有效（错密码走到 400 而不是 401）
        assert (await login(env, bob)).status_code == 200
        still_valid = await env.client.post(
            "/api/auth/password",
            json={"old_password": "wrong-old", "new_password": NEW_PASSWORD},
            headers=_auth(bob_tokens["access_token"]),
        )
        assert still_valid.status_code == 400, still_valid.text
        # alice 已彻底没了
        assert (await login(env, alice)).status_code == 401
