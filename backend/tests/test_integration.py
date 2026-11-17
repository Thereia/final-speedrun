"""集成测试：现有路由接入 JWT 鉴权 + Redis 缓存后的端到端行为。

覆盖：
- main.py 的接线（中间件顺序、auth router、全局异常）
- documents / chat / preferences 的 401 / 403 与 user_id 口径（JWT username）
- documents 列表 cache-aside（读命中 / 写回填 / 上传失效）
- preferences 的缓存职责已下沉到 PreferenceManager（接口只做鉴权与序列化）
- chat 的 session 归属校验

测试 seam：内存假 Redis + 假 service / manager / graph，
不依赖真实 PostgreSQL 与 Redis（本机两者均未启动）。

运行：
    cd backend
    .venv\\Scripts\\python.exe -m pytest tests/test_integration.py -v
"""

import json
import os
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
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
from services import document_service as document_service_module
from auth.jwt import create_access_token, create_refresh_token
from cache.keys import (
    BLACKLIST_KEY,
    DOCS_LIST_KEY,
    DOCS_LIST_TTL,
    PREFS_KEY,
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
        # 删除用例会注入一份内存 store，让列表/检索读到和删除同一份数据：
        # 「删完再从列表/检索里查不到」才不是对着假数据自说自话。
        self.store = None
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
        if self.store is not None:
            return self.store.list_rows(user_id, category)
        return self.rows

    async def search(self, query: str, user_id: str, limit: int = 5):
        self.search_calls.append({"query": query, "user_id": user_id, "limit": limit})
        if self.store is not None:
            return self.store.search_rows(user_id, limit)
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
    """对话图的替身。

    生产代码现在统一用 astream(["custom", "values"]) 驱动——一次性 JSON 端点也
    走它（见 services/chat_service.py），这样流式与 JSON 共用一条执行路径。
    替身因此要提供同一条流式接口：custom 帧是节点写的事件，values 帧是每个节点
    之后的完整状态。
    """

    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def ainvoke(self, state, config=None):
        self.calls.append({"state": state, "config": config})
        return {"final_response": "answering", "knowledge_points": ["kp"], "selected_tools": []}

    async def astream(self, state, config=None, stream_mode=None):
        self.calls.append({"state": state, "config": config, "stream_mode": stream_mode})
        yield "custom", {"type": "token", "text": "answering"}
        yield "values", {
            "final_response": "answering",
            "knowledge_points": ["kp"],
            "selected_tools": [],
        }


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
    """文档用例现在都走 services.document_service 这个单例，替身打在它的 ingestion 上。"""
    fake = _FakeIngestion()
    monkeypatch.setattr(documents_module.document_service, "ingestion_service", fake)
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
    monkeypatch.setattr(documents_module.document_service, "upload_dir", tmp_path)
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
# preferences：越权 403 + 缓存职责归 manager
# --------------------------------------------------------------------------


def test_get_preferences_delegates_to_manager(client, redis, manager):
    """缓存只有 manager 一份：接口每次都问 manager，自己不再读写 Redis。

    命中/回填/失效的语义在 tests/test_preference_cache.py 里针对真实 manager 验证。
    """
    first = client.get("/api/preferences/alice", headers=_headers("alice"))
    second = client.get("/api/preferences/alice", headers=_headers("alice"))

    assert first.status_code == second.status_code == 200
    assert first.json()["user_id"] == "alice"
    assert manager.get_calls == ["alice", "alice"]
    assert PREFS_KEY.format(user_id="alice") not in redis.values


def test_get_preferences_rejects_other_user(client, redis, manager):
    resp = client.get("/api/preferences/bob", headers=_headers("alice"))

    assert resp.status_code == 403
    assert "偏好" in resp.json()["message"]
    assert manager.get_calls == []


def test_update_preferences_delegates_to_manager(client, redis, manager):
    resp = client.patch(
        "/api/preferences/alice",
        json={"depth": "brief"},
        headers=_headers("alice"),
    )

    assert resp.status_code == 200
    assert resp.json()["preference"]["depth"] == "brief"
    assert manager.save_calls[0].depth == "brief"
    # 失效缓存是 manager.save 的职责，接口不直接删 key
    assert PREFS_KEY.format(user_id="alice") not in redis.deleted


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
    monkeypatch.setattr(documents_module.document_service, "upload_dir", tmp_path)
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


# --------------------------------------------------------------------------
# documents：上传编排（服务化之后的行为回归）
# --------------------------------------------------------------------------


def test_upload_uses_filename_stem_as_title_and_saves_bytes(
    client, redis, ingestion, monkeypatch, tmp_path
):
    """标题取原始文件名 stem，文件按 UUID 落到 uploads/ 下。"""
    monkeypatch.setattr(documents_module.document_service, "upload_dir", tmp_path)

    resp = client.post(
        "/api/documents/upload",
        params={"category": "试卷"},
        headers=_headers("alice"),
        files={"file": ("编译原理第三章.pdf", b"%PDF-1.4 exam", "application/pdf")},
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["title"] == "编译原理第三章"
    assert ingestion.ingest_calls[0]["title"] == "编译原理第三章"
    assert ingestion.ingest_calls[0]["category"] == "试卷"

    saved = list(tmp_path.iterdir())
    assert len(saved) == 1, f"落盘文件数量不对：{saved}"
    assert saved[0].suffix == ".pdf"
    assert saved[0].read_bytes() == b"%PDF-1.4 exam"
    # 落盘文件名是 UUID，不是用户可控的文件名
    assert saved[0].stem != "编译原理第三章"


def test_upload_failure_removes_orphan_file(client, redis, monkeypatch, tmp_path):
    """入库失败时不能把半成品文件留在 uploads/。"""

    class _BoomIngestion:
        async def ingest(self, **kwargs):
            raise RuntimeError("parse failed")

    monkeypatch.setattr(
        documents_module.document_service, "ingestion_service", _BoomIngestion()
    )
    monkeypatch.setattr(documents_module.document_service, "upload_dir", tmp_path)

    resp = client.post(
        "/api/documents/upload",
        params={"category": "课件"},
        headers=_headers("alice"),
        files={"file": ("notes.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )

    assert resp.status_code == 500
    assert list(tmp_path.iterdir()) == []


# --------------------------------------------------------------------------
# documents：级联删除（内存 store + 假 Redis）
# --------------------------------------------------------------------------


class _FakeDocumentsStore:
    """内存版 documents / document_chunks。

    删除用例要断言「行真的没了、切片真的没了、列表/检索立刻看不到」，
    所以让假 ingestion 与假 session 共用这一份数据，而不是各自返回常量。
    """

    def __init__(self) -> None:
        self.documents: dict[str, dict] = {}
        self.chunks: dict[str, list[dict]] = {}

    def add_document(
        self,
        document_id: str,
        *,
        user_id: str,
        title: str,
        category: str = "课件",
        file_path: str = "",
        chunk_count: int = 1,
    ) -> None:
        self.documents[document_id] = {
            "id": document_id,
            "user_id": user_id,
            "title": title,
            "category": category,
            "doc_type": "pdf",
            "file_path": file_path,
            "created_at": "2026-11-16T10:00:00",
        }
        self.chunks[document_id] = [
            {
                "content": f"{title} 第 {i + 1} 段",
                "page_number": i + 1,
                "chunk_index": i,
                "doc_title": title,
                "category": category,
                "score": 0.9,
            }
            for i in range(chunk_count)
        ]

    def list_rows(self, user_id: str, category: str | None = None) -> list[dict]:
        return [
            {
                "document_id": doc_id,
                "title": doc["title"],
                "category": doc["category"],
                "doc_type": doc["doc_type"],
                "chunk_count": len(self.chunks.get(doc_id, [])),
                "created_at": doc["created_at"],
            }
            for doc_id, doc in self.documents.items()
            if doc["user_id"] == user_id
            and (category is None or doc["category"] == category)
        ]

    def search_rows(self, user_id: str, limit: int = 5) -> list[dict]:
        hits: list[dict] = []
        for doc_id, doc in self.documents.items():
            if doc["user_id"] == user_id:
                hits.extend(self.chunks.get(doc_id, []))
        return hits[:limit]


class _FakeResult:
    def __init__(self, rows: list[dict] | None = None, rowcount: int = 0) -> None:
        self._rows = rows or []
        self.rowcount = rowcount

    def mappings(self):
        return self

    def first(self):
        return self._rows[0] if self._rows else None


class _FakeSession:
    """把 document_service 发出的三段 SQL 落到内存 store 上。

    刻意按 SQL 文本分派（而不是把 service 方法整体打桩），这样
    「先删切片、再删文档行」的顺序与 user_id 归属条件都真的被执行到。
    """

    def __init__(self, store: _FakeDocumentsStore) -> None:
        self.store = store

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def execute(self, statement, params: dict | None = None) -> _FakeResult:
        sql = " ".join(str(getattr(statement, "text", statement)).split()).lower()
        params = params or {}
        doc_id = str(params.get("document_id"))

        if sql.startswith("select"):
            doc = self.store.documents.get(doc_id)
            return _FakeResult(rows=[doc] if doc else [])

        if sql.startswith("delete from document_chunks"):
            return _FakeResult(rowcount=len(self.store.chunks.pop(doc_id, [])))

        if sql.startswith("delete from documents"):
            doc = self.store.documents.get(doc_id)
            if doc is None or doc["user_id"] != params.get("user_id"):
                return _FakeResult(rowcount=0)
            del self.store.documents[doc_id]
            return _FakeResult(rowcount=1)

        raise AssertionError(f"未预期的 SQL: {sql}")


class _LostRaceSession(_FakeSession):
    """模拟并发删除里输掉的一方：SELECT 还能看到文档，DELETE 已经删不到行。"""

    async def execute(self, statement, params: dict | None = None) -> _FakeResult:
        sql = " ".join(str(getattr(statement, "text", statement)).split()).lower()
        if sql.startswith("delete from documents"):
            return _FakeResult(rowcount=0)
        return await super().execute(statement, params)


@pytest.fixture
def store(monkeypatch, tmp_path) -> _FakeDocumentsStore:
    """把文档用例的库与 uploads 都换成内存替身，并让假 ingestion 读同一份数据。"""
    fake_store = _FakeDocumentsStore()

    fake_ingestion = _FakeIngestion()
    fake_ingestion.store = fake_store

    monkeypatch.setattr(
        documents_module.document_service, "ingestion_service", fake_ingestion
    )
    monkeypatch.setattr(documents_module.document_service, "upload_dir", tmp_path)
    monkeypatch.setattr(
        document_service_module, "get_session", lambda: _FakeSession(fake_store)
    )
    return fake_store


def _doc_file(tmp_path: Path, document_id: str) -> Path:
    path = tmp_path / f"{document_id}.pdf"
    path.write_bytes(b"%PDF-1.4 fake")
    return path


def test_delete_removes_rows_chunks_file_and_both_cache_keys(
    client, redis, store, tmp_path
):
    """删除 = documents 行 + 全部切片 + 落盘文件 + all/category 两个列表缓存 key。"""
    doc_id = str(uuid.uuid4())
    path = _doc_file(tmp_path, doc_id)
    store.add_document(
        doc_id,
        user_id="alice",
        title="编译原理",
        category="试卷",
        file_path=str(path),
        chunk_count=3,
    )
    all_key = DOCS_LIST_KEY.format(user_id="alice", category="all")
    category_key = DOCS_LIST_KEY.format(user_id="alice", category="试卷")
    redis.values[all_key] = json.dumps({"documents": [], "total": 0})
    redis.values[category_key] = json.dumps({"documents": [], "total": 0})

    resp = client.delete(f"/api/documents/{doc_id}", headers=_headers("alice"))

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"document_id": doc_id, "deleted": True}
    assert doc_id not in store.documents, "documents 行没删"
    assert doc_id not in store.chunks, "document_chunks 没级联删"
    assert not path.exists(), "uploads/ 里的落盘文件没清理"
    assert all_key not in redis.values, "列表缓存 all key 没失效"
    assert category_key not in redis.values, "列表缓存 category key 没失效"
    assert set(redis.deleted) >= {all_key, category_key}


def test_list_after_delete_does_not_serve_stale_cache(client, redis, store):
    """删除后立刻查列表：必须是缓存被主动失效 + 重新查库，而不是等 TTL 过期。"""
    doc_id = str(uuid.uuid4())
    store.add_document(doc_id, user_id="alice", title="唯一一篇", category="课件")

    before = client.get("/api/documents/list", headers=_headers("alice"))
    assert before.status_code == 200
    assert [d["document_id"] for d in before.json()["documents"]] == [doc_id]

    all_key = DOCS_LIST_KEY.format(user_id="alice", category="all")
    assert all_key in redis.values  # 列表已经进缓存

    assert (
        client.delete(f"/api/documents/{doc_id}", headers=_headers("alice")).status_code
        == 200
    )
    assert all_key not in redis.values  # 主动删掉，不是等 TTL

    after = client.get("/api/documents/list", headers=_headers("alice"))
    assert after.status_code == 200
    assert after.json() == {"documents": [], "total": 0}
    # 失效之后又回填了，回填的是删除后的结果
    assert all_key in redis.values
    assert json.loads(redis.values[all_key])["documents"] == []


def test_search_after_delete_no_longer_hits_chunks(client, redis, store):
    doc_id = str(uuid.uuid4())
    store.add_document(doc_id, user_id="alice", title="操作系统讲义", chunk_count=2)

    before = client.get(
        "/api/documents/search", params={"query": "调度"}, headers=_headers("alice")
    )
    assert before.status_code == 200
    assert len(before.json()["results"]) == 2
    assert {hit["doc_title"] for hit in before.json()["results"]} == {"操作系统讲义"}

    assert (
        client.delete(f"/api/documents/{doc_id}", headers=_headers("alice")).status_code
        == 200
    )

    after = client.get(
        "/api/documents/search", params={"query": "调度"}, headers=_headers("alice")
    )
    assert after.status_code == 200
    assert after.json()["results"] == []


def test_delete_other_users_document_returns_403_envelope(client, redis, store):
    doc_id = str(uuid.uuid4())
    store.add_document(doc_id, user_id="bob", title="bob 的文档")

    resp = client.delete(f"/api/documents/{doc_id}", headers=_headers("alice"))

    assert resp.status_code == 403
    body = resp.json()
    assert body["code"] == 403
    assert body["message"]
    assert body["trace_id"] == resp.headers["X-Trace-Id"]
    assert doc_id in store.documents, "越权请求不能动别人的数据"
    assert store.chunks[doc_id], "越权请求不能删别人的切片"


def test_delete_missing_document_returns_404_envelope(client, redis, store):
    resp = client.delete(f"/api/documents/{uuid.uuid4()}", headers=_headers("alice"))

    assert resp.status_code == 404
    body = resp.json()
    assert body["code"] == 404
    assert body["message"]
    assert body["trace_id"] == resp.headers["X-Trace-Id"]


def test_delete_malformed_id_returns_404_not_500(client, redis, store):
    resp = client.delete("/api/documents/not-a-uuid", headers=_headers("alice"))

    assert resp.status_code == 404, resp.text
    assert resp.json()["code"] == 404


def test_delete_twice_sequentially_second_is_404(client, redis, store, tmp_path):
    doc_id = str(uuid.uuid4())
    store.add_document(
        doc_id,
        user_id="alice",
        title="只有一份",
        file_path=str(_doc_file(tmp_path, doc_id)),
    )

    assert (
        client.delete(f"/api/documents/{doc_id}", headers=_headers("alice")).status_code
        == 200
    )
    second = client.delete(f"/api/documents/{doc_id}", headers=_headers("alice"))

    assert second.status_code == 404
    assert second.json()["code"] == 404


def test_delete_losing_concurrent_race_returns_404_not_500(
    client, redis, store, monkeypatch
):
    """并发删除输掉的一方（SELECT 命中、DELETE 删不到行）按 404 处理，不能 500。"""
    doc_id = str(uuid.uuid4())
    store.add_document(doc_id, user_id="alice", title="竞态文档")

    monkeypatch.setattr(
        document_service_module, "get_session", lambda: _LostRaceSession(store)
    )

    resp = client.delete(f"/api/documents/{doc_id}", headers=_headers("alice"))

    assert resp.status_code == 404, resp.text
    assert resp.json()["code"] == 404


def test_concurrent_delete_same_document_never_500(client, redis, store):
    """两个请求同时删同一篇：一个成功、一个 404，不能有 500。"""
    doc_id = str(uuid.uuid4())
    store.add_document(doc_id, user_id="alice", title="并发文档")

    def _delete_once(_):
        # 每个线程独立的 TestClient；不套 with，避免触发 lifespan 里对真实
        # DB/Redis 的初始化（本文件其余用例同样不跑 lifespan）
        return TestClient(app).delete(
            f"/api/documents/{doc_id}", headers=_headers("alice")
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = sorted(pool.map(_delete_once, range(2)))

    assert 500 not in statuses, f"并发删除出现 500：{statuses}"
    assert statuses == [200, 404], f"并发删除结果不符合预期：{statuses}"
    assert doc_id not in store.documents
