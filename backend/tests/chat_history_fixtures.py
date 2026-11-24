"""对话链路历史用例的共用装配（只被 test_chat_history_unit / _db 使用）。

这一层回答一个问题：怎样把「图 + API 层持有的四个依赖」换成内存替身，让用例
能真打 HTTP 却又不碰 PostgreSQL。真实库用例反过来是另一条路——它们用 conftest
的 ``db`` 夹具，要的就是真 PostgreSQL 上的 SQL 语义。

放这里而不是 conftest：只有这两批用例需要它，全局夹具保持最小。
"""

from __future__ import annotations

import pytest

from agent.graph import build_graph
from chat_test_utils import (
    FakeIngestion,
    FakeLearner,
    FakeLLM,
    FakeNotebookService,
    InMemoryChatRepository,
    headers_for,
    install_agent_deps,
    install_api_deps,
)


class Deps:
    """一次装配：假 LLM / 假检索 / 内存仓储 / 假笔记本服务 + 真图（节点已换替身）。

    注意装的是 ``build_graph()`` 而不是默认全局图：图结构走真代码，只有节点内部
    的外部依赖被换掉，所以「历史怎么喂进图」这类接缝才测得到。
    """

    def __init__(self, monkeypatch):
        self.llm = FakeLLM()
        self.ingestion = FakeIngestion()
        self.notebooks = FakeNotebookService()
        self.repository = InMemoryChatRepository()
        self.learner = FakeLearner()
        install_agent_deps(monkeypatch, self.llm, self.ingestion)
        self.graph = build_graph()
        install_api_deps(
            monkeypatch,
            graph=self.graph,
            learner=self.learner,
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
    """只记录进入图的 state，不跑节点：用来看"喂给模型的历史是哪几条"。"""

    def __init__(self) -> None:
        self.states: list[dict] = []

    async def astream(self, state, stream_mode=None):
        self.states.append(state)
        yield "values", {"knowledge_points": [], "selected_tools": []}


class ExplodingGraph:
    """图一开始就炸：这一轮不该留下任何消息或运行记录。"""

    async def astream(self, *args, **kwargs):
        raise RuntimeError("图挂了")
        yield  # pragma: no cover - 让它成为异步生成器


def chat_once(client, notebook_id: str, message: str, user: str = "alice") -> dict:
    """跑一轮对话，返回响应体（含 notebook_id）。"""
    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": message},
        headers=headers_for(user),
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def history_of(client, notebook_id: str, user: str = "alice") -> list[dict]:
    """本笔记本的消息历史（GET /api/notebooks/{id}/messages）。"""
    resp = client.get(
        f"/api/notebooks/{notebook_id}/messages", headers=headers_for(user)
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["messages"]


def list_ids(client, user: str = "alice") -> list[str]:
    """笔记本列表里的 id（按接口返回顺序，用来断言排序口径）。"""
    resp = client.get("/api/notebooks", headers=headers_for(user))
    assert resp.status_code == 200, resp.text
    return [row["notebook_id"] for row in resp.json()["notebooks"]]
