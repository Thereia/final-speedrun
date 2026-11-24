"""集成测试：路由接线、鉴权 envelope、偏好缓存职责、对话端点的归属口径。

覆盖：
- main.py 的接线（中间件顺序、五个 router、全局异常）
- 401 / 403 / 404 / 500 的统一 envelope 与 trace_id
- preferences 把缓存职责交给 manager（接口自己不再读写 Redis）
- 对话端点挂在笔记本下：401 / 403（别人的笔记本）/ 404（不存在或跨笔记本的会话）

文档 / 文件相关的用例已随旧链路一起迁到 tests/test_notebooks_api.py 与
tests/test_file_dedup.py（它们用真实 PostgreSQL，DB 不可达时自动 skip）；
对话的多轮上下文与持久化在 tests/test_chat_history_unit.py 与
 tests/test_chat_history_db.py。

测试 seam：内存假 Redis + 假 service / manager / 仓储，不依赖真实 PostgreSQL。

运行：
    cd backend
    .venv\\Scripts\\python.exe -m pytest tests/test_integration.py -v
"""

import os
import sys
import uuid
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
import api.preferences as preferences_module
from auth.jwt import create_access_token, create_refresh_token
from cache.keys import BLACKLIST_KEY, PREFS_KEY
from main import app
from preferences.schemas import UserPreference

from chat_test_utils import (
    FakeLearner,
    FakeNotebookService,
    FakeRedis,
    InMemoryChatRepository,
    headers_for,
)

# --------------------------------------------------------------------------
# 测试替身
# --------------------------------------------------------------------------


class _FakeManager:
    def __init__(self) -> None:
        self.get_calls: list[str] = []
        self.save_calls: list[UserPreference] = []

    async def get(self, user_id: str) -> UserPreference:
        self.get_calls.append(user_id)
        return UserPreference(user_id=user_id)

    async def save(self, pref: UserPreference) -> None:
        self.save_calls.append(pref)


class _FakeGraph:
    """对话图的替身。

    生产代码统一用 astream(["custom", "values"]) 驱动（一次性 JSON 端点也走它，
    见 services/chat_service.py），这样流式与 JSON 共用一条执行路径。
    """

    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def astream(self, state, stream_mode=None):
        self.calls.append({"state": state, "stream_mode": stream_mode})
        yield "custom", {"type": "token", "text": "answering"}
        yield "values", {
            "final_response": "answering",
            "knowledge_points": ["kp"],
            "selected_tools": [],
        }


# --------------------------------------------------------------------------
# fixtures
# --------------------------------------------------------------------------


@pytest.fixture
def redis(monkeypatch) -> FakeRedis:
    from storage import redis_client as redis_module

    fake = FakeRedis()
    monkeypatch.setattr(redis_module, "redis_client", fake)
    return fake


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture
def manager(monkeypatch) -> _FakeManager:
    fake = _FakeManager()
    monkeypatch.setattr(preferences_module, "manager", fake)
    return fake


@pytest.fixture
def chat_deps(monkeypatch):
    """对话端点的四个注入点：图、偏好学习器、会话仓储、笔记本归属校验。"""
    learner = FakeLearner()
    graph = _FakeGraph()
    repository = InMemoryChatRepository()
    notebooks = FakeNotebookService()
    monkeypatch.setattr(chat_module, "graph", graph)
    monkeypatch.setattr(chat_module, "learner", learner)
    monkeypatch.setattr(chat_module, "repository", repository)
    monkeypatch.setattr(chat_module, "notebooks", notebooks)
    return learner, graph, repository, notebooks


def _headers(username: str = "alice") -> dict[str, str]:
    return headers_for(username)


# --------------------------------------------------------------------------
# main.py 接线
# --------------------------------------------------------------------------


def test_routers_are_registered():
    paths = app.openapi()["paths"]
    assert "/api/auth/login" in paths
    assert "/api/auth/register" in paths
    assert "/api/auth/refresh" in paths
    assert "/api/notebooks" in paths
    assert "/api/notebooks/{notebook_id}" in paths
    assert "/api/notebooks/{notebook_id}/files" in paths
    assert "/api/notebooks/{notebook_id}/chat" in paths
    assert "/api/notebooks/{notebook_id}/chat/stream" in paths
    # 旧 documents 链路已删除
    assert not [path for path in paths if path.startswith("/api/documents")]


def test_middleware_execution_order():
    """user_middleware 是“外层在前”：RequestID 最外，CORS 最内。"""
    names = [middleware.cls.__name__ for middleware in app.user_middleware]
    assert names == ["RequestIDMiddleware", "RateLimitMiddleware", "CORSMiddleware"]


def test_missing_token_returns_401_envelope_with_trace_id(client):
    resp = client.get("/api/notebooks")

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
    resp = client.get("/api/notebooks", headers={"Authorization": "Bearer not-a-jwt"})

    assert resp.status_code == 401
    assert resp.json()["message"] == "Invalid token"


def test_refresh_token_cannot_be_used_as_access_token(client, redis):
    refresh, _ = create_refresh_token("alice")
    resp = client.get("/api/notebooks", headers={"Authorization": f"Bearer {refresh}"})

    assert resp.status_code == 401
    assert resp.json()["message"] == "Wrong token type"


def test_blacklisted_access_token_is_rejected(client, redis):
    token, jti = create_access_token("alice")
    redis.values[BLACKLIST_KEY.format(jti=jti)] = "1"

    resp = client.get("/api/notebooks", headers={"Authorization": f"Bearer {token}"})

    assert resp.status_code == 401
    assert resp.json()["message"] == "Token revoked"


# --------------------------------------------------------------------------
# 对话端点：鉴权与归属口径
# --------------------------------------------------------------------------


def test_chat_uses_jwt_identity_and_notebook(client, redis, chat_deps):
    _learner, graph, _repository, notebooks = chat_deps
    notebook_id = notebooks.new("alice")

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "讲一下 FIRST 集", "user_id": "bob"},  # 伪造的身份字段会被忽略
        headers=_headers("alice"),
    )

    assert resp.status_code == 200, resp.text
    state = graph.calls[0]["state"]
    assert state["user_id"] == "alice"
    assert state["notebook_id"] == notebook_id
    # 会话层已合并：state 里只有一个 notebook_id，响应也只有 notebook_id
    assert "conversation_id" not in state
    assert resp.json()["notebook_id"] == notebook_id


def test_chat_rejects_notebook_owned_by_another_user(client, redis, chat_deps):
    """别人的笔记本：404（不是 403）。归属口径只剩「是不是我的」一条。"""
    _learner, _graph, _repository, notebooks = chat_deps
    notebook_id = notebooks.new("bob")

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "hi"},
        headers=_headers("alice"),
    )

    assert resp.status_code == 404
    assert resp.json()["code"] == 404
    assert resp.json()["message"]


def test_chat_returns_404_for_missing_notebook(client, redis, chat_deps):
    resp = client.post(
        f"/api/notebooks/{uuid.uuid4()}/chat",
        json={"message": "hi"},
        headers=_headers("alice"),
    )

    assert resp.status_code == 404
    assert resp.json()["code"] == 404


def test_chat_reuses_own_notebook(client, redis, chat_deps):
    """同一个笔记本的第二轮：历史从库里读，进入图的消息带着第一轮的问答。"""
    _learner, graph, repository, notebooks = chat_deps
    notebook_id = notebooks.new("alice")

    first = client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "第一问"},
        headers=_headers("alice"),
    )
    assert first.status_code == 200, first.text
    assert first.json()["notebook_id"] == notebook_id

    second = client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "继续"},
        headers=_headers("alice"),
    )

    assert second.status_code == 200
    # 第二轮进入图的消息里带着第一轮的问答
    assert len(graph.calls[1]["state"]["messages"]) == 3
    assert [row["role"] for row in repository.rows(notebook_id)] == [
        "user",
        "assistant",
        "user",
        "assistant",
    ]


def test_chat_does_not_touch_session_owner_cache(client, redis, chat_deps):
    """归属由 notebooks.user_id 保证（会话层已合并），不再有 Redis 会话缓存。"""
    _learner, _graph, _repository, notebooks = chat_deps
    notebook_id = notebooks.new("alice")

    client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "hi"},
        headers=_headers("alice"),
    )

    assert not [key for key in redis.values if key.startswith("session:")]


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


# 只依赖内存替身 / 纯函数，不连 PostgreSQL、Redis 或外部 LLM
pytestmark = pytest.mark.unit
