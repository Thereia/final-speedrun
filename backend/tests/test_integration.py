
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

import modules.chat.api as chat_module
from modules.auth.jwt import create_access_token, create_refresh_token
from infra.cache.keys import BLACKLIST_KEY
from main import app

from chat_test_utils import (
    FakeNotebookService,
    FakePreferenceStore,
    FakeRedis,
    FakeReviewScheduler,
    InMemoryChatRepository,
    headers_for,
)



class _FakeGraph:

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
def chat_deps(monkeypatch):
    """对话端点的注入点：图、仓储、笔记本归属校验、偏好存储、复盘调度。"""
    graph = _FakeGraph()
    repository = InMemoryChatRepository()
    notebooks = FakeNotebookService()
    preferences = FakePreferenceStore()
    scheduler = FakeReviewScheduler()
    monkeypatch.setattr(chat_module, "graph", graph)
    monkeypatch.setattr(chat_module, "repository", repository)
    monkeypatch.setattr(chat_module, "notebooks", notebooks)
    monkeypatch.setattr(chat_module, "preferences", preferences)
    monkeypatch.setattr(chat_module, "scheduler", scheduler)
    return graph, repository, notebooks, scheduler


def _headers(username: str = "alice") -> dict[str, str]:
    return headers_for(username)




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
    assert not [path for path in paths if path.startswith("/api/documents")]


def test_middleware_execution_order():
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




def test_chat_uses_jwt_identity_and_notebook(client, redis, chat_deps):
    graph, _repository, notebooks, _scheduler = chat_deps
    notebook_id = notebooks.new("alice")

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "讲一下 FIRST 集", "user_id": "bob"},
        headers=_headers("alice"),
    )

    assert resp.status_code == 200, resp.text
    state = graph.calls[0]["state"]
    assert state["user_id"] == "alice"
    assert state["notebook_id"] == notebook_id
    assert "conversation_id" not in state
    assert resp.json()["notebook_id"] == notebook_id


def test_chat_rejects_notebook_owned_by_another_user(client, redis, chat_deps):
    _graph, _repository, notebooks, _scheduler = chat_deps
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
    graph, repository, notebooks, _scheduler = chat_deps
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
    assert len(graph.calls[1]["state"]["messages"]) == 3
    assert [row["role"] for row in repository.rows(notebook_id)] == [
        "user",
        "assistant",
        "user",
        "assistant",
    ]


def test_chat_does_not_touch_session_owner_cache(client, redis, chat_deps):
    _graph, _repository, notebooks, _scheduler = chat_deps
    notebook_id = notebooks.new("alice")

    client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "hi"},
        headers=_headers("alice"),
    )

    assert not [key for key in redis.values if key.startswith("session:")]


pytestmark = pytest.mark.unit

class _DetailNotebooks:

    async def get(self, notebook_id: str, user_id: str) -> dict:
        return {
            "notebook_id": notebook_id,
            "title": "详情",
            "created_at": None,
            "updated_at": None,
            "last_message_at": None,
            "file_count": 0,
            "message_count": 0,
            "is_pinned": False,
            "is_archived": False,
            "files": [],
        }


def test_notebook_detail_fires_preference_review_after_return(monkeypatch, client, redis, chat_deps):
    import modules.notebook.api as notebooks_module
    from chat_test_utils import FakeReviewScheduler

    scheduler = FakeReviewScheduler()
    monkeypatch.setattr(notebooks_module, "notebook_service", _DetailNotebooks())
    monkeypatch.setattr(notebooks_module, "scheduler", scheduler)
    notebook_id = str(uuid.uuid4())

    resp = client.get(f"/api/notebooks/{notebook_id}", headers=_headers("alice"))

    assert resp.status_code == 200, resp.text
    assert scheduler.opens == [("alice", notebook_id)]
