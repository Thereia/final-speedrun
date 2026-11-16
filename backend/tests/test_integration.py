"""集成测试：现有路由接入 JWT 鉴权 + Redis 缓存后的端到端行为。

覆盖：
- main.py 的接线（中间件顺序、auth router、全局异常）
- documents / chat / preferences 的 401 / 403 与 user_id 口径（JWT username）
- documents 列表 cache-aside（读命中 / 写回填 / 上传失效）
- preferences cache-aside 与手动更新后的缓存失效
- chat 的 session 归属校验

测试 seam：内存假 Redis + 假 service / manager / graph，
不依赖真实 PostgreSQL 与 Redis（本机两者均未启动）。

运行：
    cd backend
    .venv\\Scripts\\python.exe -m pytest tests/test_integration.py -v
"""

import os
import sys
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
os.chdir(BACKEND_ROOT)
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

if not (BACKEND_ROOT / ".env").exists():
    os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost:5432/test")
    os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
    os.environ.setdefault("ZHIPU_API_KEY", "test-key")
    os.environ.setdefault("SECRET_KEY", "test-secret")

from fastapi.testclient import TestClient

import api.chat as chat_module
import api.documents as documents_module
import api.preferences as preferences_module
from parsers.ingestion import IngestResult
from auth.jwt import create_access_token, create_refresh_token
from cache.keys import (
    BLACKLIST_KEY,
    DOCS_LIST_KEY,
    DOCS_LIST_TTL,
    PREFS_KEY,
    PREFS_TTL,
    SESSION_UID_KEY,
    SESSION_UID_TTL,
)
from main import app
from preferences.schemas import UserPreference

# --------------------------------------------------------------------------
# 测试替身
# --------------------------------------------------------------------------


class _FakeRedis:
    """只实现本次接入用到的方法，语义对齐 redis-py（decode_responses=True）。"""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.expires: dict[str, int] = {}
        self.counters: dict[str, int] = {}
        self.deleted: list[str] = []
        self.fail = False
        self.fail_get = False

    def _check(self) -> None:
        if self.fail:
            raise ConnectionError("redis down")

    async def get(self, key: str):
        self._check()
        if self.fail_get:
            raise ConnectionError("redis read down")
        return self.values.get(key)

    async def set(self, key: str, value, ex: int | None = None) -> bool:
        self._check()
        self.values[key] = value if isinstance(value, str) else str(value)
        if ex is not None:
            self.expires[key] = ex
        return True

    async def setex(self, key: str, ttl: int, value) -> bool:
        self._check()
        self.values[key] = value if isinstance(value, str) else str(value)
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

    async def exists(self, key: str) -> int:
        self._check()
        return 1 if key in self.values else 0

    async def incr(self, key: str) -> int:
        self._check()
        self.counters[key] = self.counters.get(key, 0) + 1
        return self.counters[key]

    async def expire(self, key: str, ttl: int) -> bool:
        self._check()
        self.expires[key] = ttl
        return True


class _FakeIngestion:
    chunk_count = 3

    def __init__(self) -> None:
        self.list_calls: list[dict] = []
        self.search_calls: list[dict] = []
        self.ingest_calls: list[dict] = []
        self.rows: list[dict] = [
            {
                "document_id": "doc-1",
                "title": "编译原理",
                "category": "课件",
                "doc_type": "pdf",
                "chunk_count": 3,
                "created_at": "2026-11-16T10:00:00",
            }
        ]

    async def list_documents(self, user_id: str, category: str | None = None):
        self.list_calls.append({"user_id": user_id, "category": category})
        return self.rows

    async def search(self, query: str, user_id: str, limit: int = 5):
        self.search_calls.append({"query": query, "user_id": user_id, "limit": limit})
        return [
            {
                "content": "FIRST 集",
                "page_number": 1,
                "chunk_index": 0,
                "doc_title": "编译原理",
                "category": "课件",
                "score": 0.9,
            }
        ]

    async def ingest(
        self, file_path, user_id, category="课件", extra_metadata=None, title=None
    ):
        self.ingest_calls.append(
            {
                "file_path": file_path,
                "user_id": user_id,
                "category": category,
                "title": title,
            }
        )
        return IngestResult(
            document_id="doc-uploaded",
            title=title or "doc-uploaded",
            chunk_count=self.chunk_count,
        )


class _FakeLearner:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def learn(
        self, user_id: str, user_message: str, session_id: str | None = None
    ) -> None:
        self.calls.append(
            {"user_id": user_id, "user_message": user_message, "session_id": session_id}
        )


class _FakeGraph:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def ainvoke(self, state, config=None):
        self.calls.append({"state": state, "config": config})
        return {"final_response": "answering", "knowledge_points": ["kp"], "selected_tools": []}


class _FakeManager:
    def __init__(self) -> None:
        self.get_calls: list[str] = []
        self.save_calls: list[UserPreference] = []

    async def get(self, user_id: str) -> UserPreference:
        self.get_calls.append(user_id)
        return UserPreference(user_id=user_id)

    async def save(self, pref: UserPreference) -> None:
        self.save_calls.append(pref)


# --------------------------------------------------------------------------
# fixtures
# --------------------------------------------------------------------------


@pytest.fixture
def redis(monkeypatch) -> _FakeRedis:
    from storage import redis_client as redis_module

    fake = _FakeRedis()
    monkeypatch.setattr(redis_module, "redis_client", fake)
    return fake


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture
def ingestion(monkeypatch) -> _FakeIngestion:
    fake = _FakeIngestion()
    monkeypatch.setattr(documents_module, "ingestion_service", fake)
    return fake


@pytest.fixture
def chat_deps(monkeypatch):
    learner, graph = _FakeLearner(), _FakeGraph()
    monkeypatch.setattr(chat_module, "learner", learner)
    monkeypatch.setattr(chat_module, "graph", graph)
    return learner, graph


@pytest.fixture
def manager(monkeypatch) -> _FakeManager:
    fake = _FakeManager()
    monkeypatch.setattr(preferences_module, "manager", fake)
    return fake


def _headers(username: str = "alice") -> dict[str, str]:
    token, _ = create_access_token(username)
    return {"Authorization": f"Bearer {token}"}


# --------------------------------------------------------------------------
# main.py 接线
# --------------------------------------------------------------------------


def test_auth_router_is_registered():
    paths = app.openapi()["paths"]
    assert "/api/auth/login" in paths
    assert "/api/auth/register" in paths
    assert "/api/auth/refresh" in paths
    assert "/api/documents/list" in paths


def test_middleware_execution_order():
    """user_middleware 是“外层在前”：RequestID 最外，CORS 最内。"""
    names = [middleware.cls.__name__ for middleware in app.user_middleware]
    assert names == ["RequestIDMiddleware", "RateLimitMiddleware", "CORSMiddleware"]


def test_missing_token_returns_401_envelope_with_trace_id(client):
    resp = client.get("/api/documents/list")

    assert resp.status_code == 401
    body = resp.json()
    assert body["code"] == 401
    assert body["trace_id"] == resp.headers["X-Trace-Id"]
    assert resp.headers["WWW-Authenticate"] == "Bearer"


def test_unknown_api_path_returns_404_envelope(client):
    resp = client.get("/api/does-not-exist")

    assert resp.status_code == 404
    assert resp.json()["code"] == 404
    assert resp.json()["trace_id"] == resp.headers["X-Trace-Id"]


def test_forged_token_is_rejected(client, redis):
    resp = client.get("/api/documents/list", headers={"Authorization": "Bearer not-a-jwt"})

    assert resp.status_code == 401
    assert resp.json()["message"] == "Invalid token"


def test_refresh_token_cannot_be_used_as_access_token(client, redis):
    refresh, _ = create_refresh_token("alice")
    resp = client.get(
        "/api/documents/list", headers={"Authorization": f"Bearer {refresh}"}
    )

    assert resp.status_code == 401
    assert resp.json()["message"] == "Wrong token type"


def test_blacklisted_access_token_is_rejected(client, redis):
    token, jti = create_access_token("alice")
    redis.values[BLACKLIST_KEY.format(jti=jti)] = "1"

    resp = client.get("/api/documents/list", headers={"Authorization": f"Bearer {token}"})

    assert resp.status_code == 401
    assert resp.json()["message"] == "Token revoked"


# --------------------------------------------------------------------------
# documents：鉴权 + cache-aside + 上传失效
# --------------------------------------------------------------------------


def test_documents_list_uses_jwt_username_and_fills_cache(client, redis, ingestion):
    resp = client.get("/api/documents/list", headers=_headers("alice"))

    assert resp.status_code == 200
    assert resp.json()["total"] == 1
    # 归属人来自 JWT，不看 query / body
    assert ingestion.list_calls == [{"user_id": "alice", "category": None}]

    cache_key = DOCS_LIST_KEY.format(user_id="alice", category="all")
    assert cache_key in redis.values
    assert redis.expires[cache_key] == DOCS_LIST_TTL


def test_documents_list_second_request_hits_cache(client, redis, ingestion):
    first = client.get("/api/documents/list", headers=_headers("alice"))
    second = client.get("/api/documents/list", headers=_headers("alice"))

    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert len(ingestion.list_calls) == 1  # 第二次未落库
    assert second.headers["X-Trace-Id"]


def test_documents_list_category_has_separate_cache_key(client, redis, ingestion):
    resp = client.get(
        "/api/documents/list", params={"category": "课件"}, headers=_headers("alice")
    )

    assert resp.status_code == 200
    assert ingestion.list_calls == [{"user_id": "alice", "category": "课件"}]
    assert DOCS_LIST_KEY.format(user_id="alice", category="课件") in redis.values


def test_documents_list_degrades_when_redis_is_down(client, redis, ingestion):
    # 只打挂缓存读取：鉴权依赖的 blacklist exists 仍可用（鉴权层故障语义由 auth 负责）
    redis.fail_get = True

    resp = client.get("/api/documents/list", headers=_headers("alice"))

    assert resp.status_code == 200
    assert resp.json()["total"] == 1
    assert ingestion.list_calls == [{"user_id": "alice", "category": None}]


def test_upload_invalidates_all_and_category_list_cache(
    client, redis, ingestion, monkeypatch, tmp_path
):
    monkeypatch.setattr(documents_module, "UPLOAD_DIR", tmp_path)
    all_key = DOCS_LIST_KEY.format(user_id="alice", category="all")
    category_key = DOCS_LIST_KEY.format(user_id="alice", category="试卷")
    redis.values[all_key] = "{}"
    redis.values[category_key] = "{}"

    resp = client.post(
        "/api/documents/upload",
        files={"file": ("exam.pdf", b"%PDF-1.4 fake", "application/pdf")},
        params={"category": "试卷"},
        headers=_headers("alice"),
    )

    assert resp.status_code == 200
    assert resp.json()["document_id"] == "doc-uploaded"
    assert ingestion.ingest_calls[0]["user_id"] == "alice"
    assert all_key not in redis.values
    assert category_key not in redis.values
    assert set(redis.deleted) >= {all_key, category_key}


def test_search_scopes_to_current_user(client, redis, ingestion):
    resp = client.get(
        "/api/documents/search", params={"query": "FIRST", "limit": 3}, headers=_headers("bob")
    )

    assert resp.status_code == 200
    assert ingestion.search_calls == [{"query": "FIRST", "user_id": "bob", "limit": 3}]


# --------------------------------------------------------------------------
# chat：请求体不再接受 user_id + session 归属校验
# --------------------------------------------------------------------------


def test_chat_request_no_longer_accepts_user_id():
    assert "user_id" not in chat_module.ChatRequest.model_fields


def test_chat_uses_jwt_user_and_binds_session(client, redis, chat_deps):
    learner, graph = chat_deps

    resp = client.post(
        "/api/chat/",
        json={"message": "讲一下 FIRST 集", "user_id": "bob"},
        headers=_headers("alice"),
    )

    assert resp.status_code == 200
    session_id = resp.json()["session_id"]
    assert graph.calls[0]["state"]["user_id"] == "alice"
    assert learner.calls[0]["user_id"] == "alice"
    # 请求体里的 user_id 被忽略，不能顶替 JWT 身份
    assert redis.values[SESSION_UID_KEY.format(session_id=session_id)] == "alice"
    assert redis.expires[SESSION_UID_KEY.format(session_id=session_id)] == SESSION_UID_TTL


def test_chat_rejects_session_owned_by_another_user(client, redis, chat_deps):
    session_id = "s-bob"
    redis.values[SESSION_UID_KEY.format(session_id=session_id)] = "bob"

    resp = client.post(
        "/api/chat/",
        json={"message": "hi", "session_id": session_id},
        headers=_headers("alice"),
    )

    assert resp.status_code == 403
    assert resp.json()["code"] == 403
    assert "session" in resp.json()["message"]


def test_chat_reuses_own_session(client, redis, chat_deps):
    _learner, graph = chat_deps
    session_id = "s-alice"
    redis.values[SESSION_UID_KEY.format(session_id=session_id)] = "alice"

    resp = client.post(
        "/api/chat/",
        json={"message": "继续", "session_id": session_id},
        headers=_headers("alice"),
    )

    assert resp.status_code == 200
    assert resp.json()["session_id"] == session_id
    assert graph.calls[0]["config"]["configurable"]["thread_id"] == session_id


# --------------------------------------------------------------------------
# preferences：越权 403 + cache-aside
# --------------------------------------------------------------------------


def test_get_preferences_fills_cache(client, redis, manager):
    first = client.get("/api/preferences/alice", headers=_headers("alice"))
    second = client.get("/api/preferences/alice", headers=_headers("alice"))

    assert first.status_code == 200
    assert first.json()["user_id"] == "alice"
    assert first.json() == second.json()
    assert manager.get_calls == ["alice"]  # 第二次命中缓存
    cache_key = PREFS_KEY.format(user_id="alice")
    assert cache_key in redis.values
    assert redis.expires[cache_key] == PREFS_TTL


def test_get_preferences_rejects_other_user(client, redis, manager):
    resp = client.get("/api/preferences/bob", headers=_headers("alice"))

    assert resp.status_code == 403
    assert "偏好" in resp.json()["message"]
    assert manager.get_calls == []


def test_update_preferences_invalidates_cache(client, redis, manager):
    cache_key = PREFS_KEY.format(user_id="alice")
    redis.values[cache_key] = '{"user_id": "alice"}'

    resp = client.patch(
        "/api/preferences/alice",
        json={"depth": "brief"},
        headers=_headers("alice"),
    )

    assert resp.status_code == 200
    assert resp.json()["preference"]["depth"] == "brief"
    assert manager.save_calls[0].depth == "brief"
    assert cache_key not in redis.values
    assert cache_key in redis.deleted


def test_update_preferences_rejects_other_user(client, redis, manager):
    resp = client.patch(
        "/api/preferences/bob",
        json={"depth": "brief"},
        headers=_headers("alice"),
    )

    assert resp.status_code == 403
    assert manager.save_calls == []


def test_upload_reports_real_chunk_count(
    client, redis, ingestion, monkeypatch, tmp_path
):
    """上传响应里的切片数必须是真实入库数，不能是硬编码 0。

    这个字段前端拿来展示"已切分为 N 段"，返回 0 会让用户以为解析失败。
    """
    monkeypatch.setattr(documents_module, "UPLOAD_DIR", tmp_path)
    ingestion.chunk_count = 3

    resp = client.post(
        "/api/documents/upload",
        params={"category": "课件"},
        headers=_headers("alice"),
        files={
            "file": (
                "notes.docx",
                b"fake-bytes",
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["chunks"] == 3, f"切片数没有如实返回：{resp.json()}"
