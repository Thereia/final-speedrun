
from __future__ import annotations

import pytest

from modules.chat.agent.graph import build_graph
from chat_test_utils import (
    FakeIngestion,
    FakeLLM,
    FakeNotebookService,
    InMemoryChatRepository,
    headers_for,
    install_agent_deps,
    install_api_deps,
)


class Deps:

    def __init__(self, monkeypatch):
        self.llm = FakeLLM()
        self.ingestion = FakeIngestion()
        self.notebooks = FakeNotebookService()
        self.repository = InMemoryChatRepository()
        install_agent_deps(monkeypatch, self.llm, self.ingestion)
        self.graph = build_graph()
        self.preferences, self.scheduler = install_api_deps(
            monkeypatch,
            graph=self.graph,
            repository=self.repository,
            notebooks=self.notebooks,
        )

    def notebook(self, user: str = "alice") -> str:
        return self.notebooks.new(user)


@pytest.fixture
def deps(monkeypatch) -> Deps:
    """把图与 API 层依赖整体换成内存替身。作用域：function，代价为零。"""
    return Deps(monkeypatch)


class RecordingGraph:

    def __init__(self) -> None:
        self.states: list[dict] = []

    async def astream(self, state, stream_mode=None):
        self.states.append(state)
        yield "values", {"knowledge_points": [], "selected_tools": []}


class ExplodingGraph:

    async def astream(self, *args, **kwargs):
        raise RuntimeError("图挂了")
        yield  # pragma: no cover - 让它成为异步生成器


def chat_once(client, notebook_id: str, message: str, user: str = "alice") -> dict:
    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": message},
        headers=headers_for(user),
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def history_of(client, notebook_id: str, user: str = "alice") -> list[dict]:
    resp = client.get(
        f"/api/notebooks/{notebook_id}/messages", headers=headers_for(user)
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["messages"]


def list_ids(client, user: str = "alice") -> list[str]:
    resp = client.get("/api/notebooks", headers=headers_for(user))
    assert resp.status_code == 200, resp.text
    return [row["notebook_id"] for row in resp.json()["notebooks"]]
