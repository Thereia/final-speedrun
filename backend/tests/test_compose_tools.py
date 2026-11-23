"""生成循环里的检索工具（ADR-002 §二.6：预检索 + 工具补搜）。"""

import asyncio
import json

import pytest
from langchain_core.messages import HumanMessage

import agent.nodes as nodes

pytestmark = pytest.mark.unit


class _FakeLLM:
    """按脚本返回若干轮：每轮是 (kind, payload) 的列表。"""

    def __init__(self, rounds, forced_text: str = "强制收尾回答 [1]。"):
        self._rounds = iter(rounds)
        self.seen_messages: list[list] = []
        self.forced_text = forced_text
        self.rounds = 0

    def stream_with_tools(self, messages, tools, *, session_id=None):
        self.seen_messages.append([dict(m) for m in messages])
        self.rounds += 1
        for item in next(self._rounds):
            yield item

    def stream(self, messages, *, session_id=None):
        """额度用尽后被强制收尾的那一轮（不带工具）。"""
        for char in self.forced_text:
            yield char


class _FakeIngestion:
    def __init__(self, results):
        self._results = results
        self.queries: list[str] = []

    async def search(self, query, notebook_id, limit):
        self.queries.append(query)
        return list(self._results)


def _state(content: str = "为什么用 A 不用 B？") -> dict:
    return {
        "user_id": "alice",
        "notebook_id": "nb-1",
        "conversation_id": "conv-1",
        "learning_path": "C",
        "messages": [HumanMessage(content=content)],
        "retrieved_context": [
            {
                "number": 1,
                "doc_title": "讲义",
                "page_number": 3,
                "content": "A 的原文",
            }
        ],
        "knowledge_points": [],
        "understanding_gaps": [],
        "exam_points": [],
        "selected_tools": [],
        "tool_results": [],
        "user_preference": {},
        "final_response": "",
        "retry_count": 0,
    }


def _tool_call(call_id: str, query: str) -> list[dict]:
    return [
        {
            "id": call_id,
            "name": "search_evidence",
            "arguments": json.dumps({"query": query}),
        }
    ]


def test_model_can_search_again_and_new_evidence_gets_next_number(monkeypatch):
    fake = _FakeLLM(
        [
            [("tool_calls", _tool_call("call-1", "B 的原文"))],
            [("text", "因为 A 与 B 的差别在 [1][2]。")],
        ]
    )
    ingestion = _FakeIngestion(
        [{"doc_title": "讲义", "page_number": 9, "content": "B 的原文"}]
    )
    monkeypatch.setattr(nodes, "_llm", fake)
    monkeypatch.setattr(nodes, "_ingestion", ingestion)

    frames: list[dict] = []
    out = asyncio.run(nodes.compose_response(_state(), writer=frames.append))

    # 补搜只发了一次，查询词来自模型给的工具参数
    assert ingestion.queries == ["B 的原文"]
    # 新片段接着预检索的编号往后排
    assert [row["number"] for row in out["retrieved_context"]] == [1, 2]
    assert out["final_response"] == "因为 A 与 B 的差别在 [1][2]。"
    # 来源帧重发的是完整快照（两段），前端整表替换
    snapshots = [f for f in frames if f["type"] == "sources"]
    assert [len(f["sources"]) for f in snapshots][-1] == 2
    # 第二轮请求里应当带上 tool 消息，模型才看得到补搜结果
    second_round = fake.seen_messages[1]
    assert any(m.get("role") == "tool" for m in second_round)


def test_search_budget_stops_further_searches(monkeypatch):
    fake = _FakeLLM(
        [
            [("tool_calls", _tool_call("c1", "第一次"))],
            [("tool_calls", _tool_call("c2", "第二次"))],
            [("tool_calls", _tool_call("c3", "第三次"))],
            [("tool_calls", _tool_call("c4", "第四次"))],
        ],
        forced_text="强制收尾回答 [1]。",
    )
    ingestion = _FakeIngestion([])
    monkeypatch.setattr(nodes, "_llm", fake)
    monkeypatch.setattr(nodes, "_ingestion", ingestion)

    out = asyncio.run(nodes.compose_response(_state()))

    # MAX_EXTRA_SEARCHES = 2：第三、四次工具调用不再执行
    assert ingestion.queries == ["第一次", "第二次"]
    # 额度用尽后强制收尾，不允许静默返回空回答
    assert out["final_response"] == "强制收尾回答 [1]。"


def test_no_tool_call_streams_answer_directly(monkeypatch):
    fake = _FakeLLM([[("text", "直接回答 [1]。")]])
    monkeypatch.setattr(nodes, "_llm", fake)
    monkeypatch.setattr(nodes, "_ingestion", _FakeIngestion([]))

    frames: list[dict] = []
    out = asyncio.run(nodes.compose_response(_state(), writer=frames.append))

    assert out["final_response"] == "直接回答 [1]。"
    assert [f["text"] for f in frames if f["type"] == "token"] == ["直接回答 [1]。"]

def test_bad_tool_arguments_degrade_instead_of_crashing(monkeypatch):
    """模型给的参数不可信：limit 是字符串也要能降级成默认值。"""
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

    out = asyncio.run(nodes.compose_response(_state()))

    assert ingestion.queries == ["A"]
    assert out["final_response"] == "回答 [1]。"


class _BrokenIngestion:
    async def search(self, query, notebook_id, limit):
        raise RuntimeError("embedding 服务挂了")


def test_extra_retrieval_failure_degrades_to_existing_evidence(monkeypatch):
    """补搜失败不能拖垮已经流出的回答：降级成一条 tool 消息。"""
    fake = _FakeLLM(
        [
            [("tool_calls", _tool_call("c1", "再搜一次"))],
            [("text", "基于已有片段回答 [1]。")],
        ]
    )
    monkeypatch.setattr(nodes, "_llm", fake)
    monkeypatch.setattr(nodes, "_ingestion", _BrokenIngestion())

    frames: list[dict] = []
    out = asyncio.run(nodes.compose_response(_state(), writer=frames.append))

    assert out["final_response"] == "基于已有片段回答 [1]。"
    results = [f for f in frames if f["type"] == "tool_result"]
    assert results and results[-1]["ok"] is False


def test_duplicate_retrieval_does_not_get_a_second_number(monkeypatch):
    """同一片段被重复命中：不重复编号，也不重复进 sources。"""
    duplicate = {
        "doc_title": "讲义",
        "page_number": 3,
        "content": "A 的原文",
    }
    fake = _FakeLLM(
        [
            [("tool_calls", _tool_call("c1", "再搜 A"))],
            [("text", "回答 [1]。")],
        ]
    )
    ingestion = _FakeIngestion([duplicate])
    monkeypatch.setattr(nodes, "_llm", fake)
    monkeypatch.setattr(nodes, "_ingestion", ingestion)

    frames: list[dict] = []
    out = asyncio.run(nodes.compose_response(_state(), writer=frames.append))

    assert [row["number"] for row in out["retrieved_context"]] == [1]
    results = [f for f in frames if f["type"] == "tool_result"]
    assert results[-1]["detail"] == "新增 0 段"


def test_tool_call_and_result_frames_are_emitted(monkeypatch):
    """ADR-002 §二.5：前端要能分清「工具调用」与「工具结果」。"""
    fake = _FakeLLM(
        [
            [("tool_calls", _tool_call("c1", "B 的原文"))],
            [("text", "回答 [1][2]。")],
        ]
    )
    monkeypatch.setattr(nodes, "_llm", fake)
    monkeypatch.setattr(
        nodes,
        "_ingestion",
        _FakeIngestion([{"doc_title": "讲义", "page_number": 9, "content": "B 的原文"}]),
    )

    frames: list[dict] = []
    asyncio.run(nodes.compose_response(_state(), writer=frames.append))

    kinds = [f["type"] for f in frames]
    assert "tool_call" in kinds and "tool_result" in kinds
    call = next(f for f in frames if f["type"] == "tool_call")
    assert call["name"] == "search_evidence"
    assert call["arguments"] == {"query": "B 的原文"}
