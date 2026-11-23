"""生成循环的状态机：生成 ↔ 工具（ADR-002 §二.2 / §二.6）。

这里的接缝是图本身：用真实 `build_graph()` 跑，验证「要工具 → 工具节点 → 回生成」
这条环，而不是在测试里手工模拟循环。
"""

import asyncio
import json

import pytest
from langchain_core.messages import HumanMessage

import agent.nodes as nodes
from agent.graph import build_graph

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _fake_prefs(monkeypatch):
    """图的第一站是加载偏好：测试里不连真库，避免跨事件循环复用连接池。"""

    class _Prefs:
        async def get_effective_config(self, user_id):
            return {}

    monkeypatch.setattr(nodes, "_pref_manager", _Prefs())


class _FakeLLM:
    """按脚本返回若干轮：每轮是 (kind, payload) 的列表。"""

    def __init__(self, rounds):
        self._rounds = iter(rounds)
        self.seen_messages: list[list] = []
        self.rounds = 0

    def stream_with_tools(self, messages, tools, *, session_id=None):
        self.seen_messages.append([dict(m) for m in messages])
        self.rounds += 1
        assert tools or self.rounds > 1, "第一轮必须带工具定义"
        for item in next(self._rounds):
            yield item


class _FakeIngestion:
    """按调用顺序返回脚本结果；用完后重复最后一份。"""

    def __init__(self, *batches):
        self._batches = [list(b) for b in batches] or [[]]
        self.queries: list[str] = []

    async def search(self, query, notebook_id, limit):
        self.queries.append(query)
        index = min(len(self.queries) - 1, len(self._batches) - 1)
        return list(self._batches[index])


class _BrokenIngestion:
    """预检索成功、补搜失败：验证失败只影响那一次工具调用。"""

    def __init__(self):
        self.calls = 0

    async def search(self, query, notebook_id, limit):
        self.calls += 1
        if self.calls == 1:
            return [{"doc_title": "讲义", "page_number": 3, "content": "A 的原文"}]
        raise RuntimeError("embedding 服务挂了")


def _state(content: str = "为什么用 A 不用 B？") -> dict:
    return {
        "user_id": "alice",
        "notebook_id": "nb-1",
        "conversation_id": "conv-1",
        "learning_path": "C",
        "messages": [HumanMessage(content=content)],
        "retrieved_context": [
            {"number": 1, "doc_title": "讲义", "page_number": 3, "content": "A 的原文"}
        ],
        "knowledge_points": [],
        "understanding_gaps": [],
        "exam_points": [],
        "selected_tools": [],
        "tool_results": [],
        "user_preference": {},
        "final_response": "",
        "retry_count": 0,
        "pending_tool_calls": [],
        "tool_messages": [],
        "search_count": 0,
        "force_final": False,
        "draft_text": "",
    }


def _tool_call(call_id: str, query: str) -> list[dict]:
    return [
        {
            "id": call_id,
            "name": "search_evidence",
            "arguments": json.dumps({"query": query}),
        }
    ]


def _run_graph(state: dict) -> dict:
    return asyncio.run(build_graph().ainvoke(state))


def test_graph_cycle_searches_again_and_numbers_continue(monkeypatch):
    fake = _FakeLLM(
        [
            [("tool_calls", _tool_call("call-1", "B 的原文"))],
            [("text", "因为 A 与 B 的差别在 [1][2]。")],
        ]
    )
    ingestion = _FakeIngestion(
        [{"doc_title": "讲义", "page_number": 3, "content": "A 的原文"}],
        [{"doc_title": "讲义", "page_number": 9, "content": "B 的原文"}],
    )
    monkeypatch.setattr(nodes, "_llm", fake)
    monkeypatch.setattr(nodes, "_ingestion", ingestion)

    out = _run_graph(_state())

    # 第一次是预检索（原句），第二次才是模型要求的补搜
    assert ingestion.queries == ["为什么用 A 不用 B？", "B 的原文"]
    assert [row["number"] for row in out["retrieved_context"]] == [1, 2]
    assert out["final_response"] == "因为 A 与 B 的差别在 [1][2]。"
    # 工具往返以 tool 消息留在状态里，供下一轮生成与排查
    assert any(m.get("role") == "tool" for m in out["tool_messages"])
    # 第二轮生成请求里带上了 tool 消息
    assert any(m.get("role") == "tool" for m in fake.seen_messages[1])


def test_graph_stops_after_two_extra_searches(monkeypatch):
    fake = _FakeLLM(
        [
            [("tool_calls", _tool_call("c1", "第一次"))],
            [("tool_calls", _tool_call("c2", "第二次"))],
            [("text", "基于已有片段作答 [1]。")],
        ]
    )
    ingestion = _FakeIngestion([])
    monkeypatch.setattr(nodes, "_llm", fake)
    monkeypatch.setattr(nodes, "_ingestion", ingestion)

    out = _run_graph(_state())

    # 第三次调用时额度已满：工具节点只回「用尽」，生成节点被强制不再给工具
    assert ingestion.queries[1:] == ["第一次", "第二次"]
    assert out["search_count"] == 2
    assert out["force_final"] is True
    assert out["final_response"] == "基于已有片段作答 [1]。"
    # 第三次生成不再给工具（force_final），模型直接作答
    assert fake.rounds == 3


def test_bad_tool_arguments_do_not_crash_the_turn(monkeypatch):
    fake = _FakeLLM(
        [
            [
                (
                    "tool_calls",
                    [
                        {
                            "id": "c1",
                            "name": "search_evidence",
                            "arguments": json.dumps({"query": "A", "limit": "abc"}),
                        }
                    ],
                )
            ],
            [("text", "回答 [1]。")],
        ]
    )
    ingestion = _FakeIngestion([])
    monkeypatch.setattr(nodes, "_llm", fake)
    monkeypatch.setattr(nodes, "_ingestion", ingestion)

    out = _run_graph(_state())

    assert ingestion.queries[1:] == ["A"]
    assert out["final_response"] == "回答 [1]。"


def test_extra_retrieval_failure_degrades_to_existing_evidence(monkeypatch):
    fake = _FakeLLM(
        [
            [("tool_calls", _tool_call("c1", "再搜一次"))],
            [("text", "基于已有片段回答 [1]。")],
        ]
    )
    monkeypatch.setattr(nodes, "_llm", fake)
    monkeypatch.setattr(nodes, "_ingestion", _BrokenIngestion())

    out = _run_graph(_state())

    assert out["final_response"] == "基于已有片段回答 [1]。"
    assert any("检索失败" in m.get("content", "") for m in out["tool_messages"])


def test_duplicate_retrieval_does_not_get_a_second_number(monkeypatch):
    duplicate = {"doc_title": "讲义", "page_number": 3, "content": "A 的原文"}
    fake = _FakeLLM(
        [
            [("tool_calls", _tool_call("c1", "再搜 A"))],
            [("text", "回答 [1]。")],
        ]
    )
    monkeypatch.setattr(nodes, "_llm", fake)
    monkeypatch.setattr(nodes, "_ingestion", _FakeIngestion([duplicate]))

    out = _run_graph(_state())

    assert [row["number"] for row in out["retrieved_context"]] == [1]


def test_tools_node_emits_call_and_result_frames(monkeypatch):
    """ADR-002 §二.5：前端要能分清「工具调用」与「工具结果」。"""
    monkeypatch.setattr(
        nodes,
        "_ingestion",
        _FakeIngestion([{"doc_title": "讲义", "page_number": 9, "content": "B 的原文"}]),
    )
    state = _state()
    state["pending_tool_calls"] = _tool_call("c1", "B 的原文")

    frames: list[dict] = []
    out = asyncio.run(nodes.execute_tools_node(state, writer=frames.append))

    kinds = [f["type"] for f in frames]
    assert "tool_call" in kinds and "tool_result" in kinds
    call = next(f for f in frames if f["type"] == "tool_call")
    assert call["arguments"] == {"query": "B 的原文"}
    assert [row["number"] for row in out["retrieved_context"]] == [1, 2]
