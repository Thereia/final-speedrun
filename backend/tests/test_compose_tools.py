
import asyncio
import json

import pytest
from langchain_core.messages import HumanMessage

import modules.chat.agent.nodes as nodes
from modules.chat.agent.graph import build_graph

pytestmark = pytest.mark.unit


class _FakeLLM:

    def __init__(self, rounds):
        self._rounds = iter(rounds)
        self.seen_messages: list[list] = []
        self.tools_seen: list[list] = []
        self.budgets: list[dict] = []
        self.rounds = 0

    def stream_with_tools(
        self,
        messages,
        tools,
        *,
        session_id=None,
        deadline_at=None,
        first_token_deadline_at=None,
        stage=None,
    ):
        self.seen_messages.append([dict(m) for m in messages])
        self.tools_seen.append(list(tools))
        self.budgets.append(
            {
                "deadline_at": deadline_at,
                "first_token_deadline_at": first_token_deadline_at,
                "stage": stage,
            }
        )
        self.rounds += 1
        for item in next(self._rounds):
            yield item


class _FakeIngestion:

    def __init__(self, *batches):
        self._batches = [list(b) for b in batches] or [[]]
        self.queries: list[str] = []
        self.file_ids: list[list[str] | None] = []

    async def search(self, query, notebook_id, user_id, limit, file_ids=None):
        self.queries.append(query)
        self.file_ids.append(file_ids)
        index = min(len(self.queries) - 1, len(self._batches) - 1)
        return list(self._batches[index])


class _BrokenIngestion:

    def __init__(self):
        self.calls = 0

    async def search(self, query, notebook_id, user_id, limit, file_ids=None):
        self.calls += 1
        if self.calls == 1:
            return [{"doc_title": "讲义", "page_number": 3, "content": "A 的原文"}]
        raise RuntimeError("embedding 服务挂了")


def _state(content: str = "为什么用 A 不用 B？") -> dict:
    return {
        "user_id": "alice",
        "notebook_id": "nb-1",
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
        "preference_snapshot": "",
        "final_response": "",
        "retry_count": 0,
        "pending_tool_calls": [],
        "tool_messages": [],
        "search_count": 0,
        "tool_rounds": 0,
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


def test_compose_passes_the_stream_and_first_token_budgets(monkeypatch):
    import time

    fake = _FakeLLM([[("text", "好 [1]。")]])
    monkeypatch.setattr(nodes, "_llm", fake)
    monkeypatch.setattr(
        nodes,
        "_ingestion",
        _FakeIngestion([{"doc_title": "讲义", "page_number": 1, "content": "原文"}]),
    )

    before = time.monotonic()
    state = {**_state(), "turn_deadline_at": before + 5}
    _run_graph(state)

    budget = fake.budgets[0]
    assert budget["stage"] == "chat_stream"
    assert budget["deadline_at"] - before <= nodes.CHAT_STREAM_BUDGET_S + 1
    assert budget["deadline_at"] - before <= 5.5, "本轮总闸没被算进去"
    assert budget["first_token_deadline_at"] <= budget["deadline_at"]
    assert budget["first_token_deadline_at"] - before <= 90.5


def test_stream_budget_only_binds_early_in_the_turn():
    import time

    now = time.monotonic()
    early = nodes._deadline_at({"turn_deadline_at": now + 240}, nodes.CHAT_STREAM_BUDGET_S)
    late = nodes._deadline_at({"turn_deadline_at": now + 100}, nodes.CHAT_STREAM_BUDGET_S)

    assert early - now <= nodes.CHAT_STREAM_BUDGET_S + 1
    assert late - now <= 100.5, "轮次后段发起的流不该被 210 提前截断"


def test_processing_tool_passes_its_own_budget(monkeypatch):
    import time

    captured: dict = {}

    class _FakeClient:
        def text(self, messages, *, session_id=None, deadline_at=None, stage=None, **kwargs):
            captured["deadline_at"] = deadline_at
            captured["stage"] = stage
            return "结果"

    monkeypatch.setattr(nodes.learning_tools, "_llm", _FakeClient())

    before = time.monotonic()
    with nodes.learning_tools.tool_evidence("片段"):
        nodes.learning_tools.knowledge_explainer.invoke({"concept": "A"})

    remaining = captured["deadline_at"] - before
    assert captured["stage"] == "tool"
    assert 0 < remaining <= nodes.learning_tools.TOOL_LLM_BUDGET_S + 1
    assert nodes.learning_tools.TOOL_LLM_BUDGET_S < nodes.TOOL_TIMEOUT_S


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

    assert ingestion.queries == ["为什么用 A 不用 B？", "B 的原文"]
    assert [row["number"] for row in out["retrieved_context"]] == [1, 2]
    assert out["final_response"] == "因为 A 与 B 的差别在 [1][2]。"
    assert any(m.get("role") == "tool" for m in out["tool_messages"])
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

    assert ingestion.queries[1:] == ["第一次", "第二次"]
    assert out["search_count"] == 2
    assert out["force_final"] is True
    assert out["final_response"] == "基于已有片段作答 [1]。"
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

class _FakeProcessingTool:

    def __init__(self, name: str, result: str = "讲解结果") -> None:
        self.name = name
        self._result = result
        self.seen: list[tuple[dict, str | None]] = []

    def invoke(self, args):
        from modules.chat.tools.learning_tools import _evidence

        self.seen.append((args, _evidence.get()))
        return self._result


def test_processing_tool_is_grounded_with_current_evidence(monkeypatch):
    fake_tool = _FakeProcessingTool("knowledge_explainer")
    monkeypatch.setattr(nodes.learning_tools, "knowledge_explainer", fake_tool)
    monkeypatch.setattr(
        nodes,
        "_ingestion",
        _FakeIngestion(
            [{"doc_title": "讲义", "page_number": 3, "content": "A 的原文"}]
        ),
    )
    monkeypatch.setattr(
        nodes,
        "_llm",
        _FakeLLM(
            [
                [
                    (
                        "tool_calls",
                        [
                            {
                                "id": "c1",
                                "name": "knowledge_explainer",
                                "arguments": json.dumps({"concept": "A"}),
                            }
                        ],
                    )
                ],
                [("text", "讲解见上 [1]。")],
            ]
        ),
    )

    out = _run_graph(_state())

    args, evidence = fake_tool.seen[0]
    assert args == {"concept": "A"}
    assert evidence and "A 的原文" in evidence
    assert any(m.get("content") == "讲解结果" for m in out["tool_messages"])
    assert out["final_response"] == "讲解见上 [1]。"


def test_tool_rounds_are_capped(monkeypatch):
    monkeypatch.setattr(
        nodes.learning_tools,
        "knowledge_explainer",
        _FakeProcessingTool("knowledge_explainer"),
    )
    monkeypatch.setattr(nodes, "_ingestion", _FakeIngestion())
    rounds = [
        [(
            "tool_calls",
            [
                {
                    "id": f"c{i}",
                    "name": "knowledge_explainer",
                    "arguments": json.dumps({"concept": "A"}),
                }
            ],
        )]
        for i in range(3)
    ]
    rounds.append([("text", "收尾回答 [1]。")])
    monkeypatch.setattr(nodes, "_llm", _FakeLLM(rounds))

    out = _run_graph(_state())

    assert out["tool_rounds"] == 3
    assert out["force_final"] is True
    assert out["final_response"] == "收尾回答 [1]。"


def test_quiz_is_not_a_chat_tool():
    names = {spec["function"]["name"] for spec in nodes.CHAT_TOOL_SPECS}
    assert "quiz_generator" not in names
    assert names == {
        "search_evidence",
        "read_document",
        "knowledge_explainer",
        "analogy_generator",
        "comparison_generator",
        "exam_point_analyzer",
    }

class _BrokenProcessingTool:
    def __init__(self, name: str) -> None:
        self.name = name

    def invoke(self, args):
        raise RuntimeError("工具模型调用失败")


def test_processing_tool_failure_emits_failed_result_and_degrades(monkeypatch):
    monkeypatch.setattr(
        nodes.learning_tools,
        "knowledge_explainer",
        _BrokenProcessingTool("knowledge_explainer"),
    )
    monkeypatch.setattr(
        nodes,
        "_ingestion",
        _FakeIngestion([{"doc_title": "讲义", "page_number": 3, "content": "A 的原文"}]),
    )
    monkeypatch.setattr(
        nodes,
        "_llm",
        _FakeLLM(
            [
                [(
                    "tool_calls",
                    [
                        {
                            "id": "c1",
                            "name": "knowledge_explainer",
                            "arguments": json.dumps({"concept": "A"}),
                        }
                    ],
                )],
                [("text", "直接用原文回答 [1]。")],
            ]
        ),
    )

    state = _state()
    state["pending_tool_calls"] = [
        {"id": "c1", "name": "knowledge_explainer", "arguments": '{"concept": "A"}'}
    ]
    frames: list[dict] = []
    out = asyncio.run(nodes.execute_tools_node(state, writer=frames.append))

    results = [f for f in frames if f["type"] == "tool_result"]
    assert results and results[-1]["ok"] is False
    assert any("工具执行失败" in m.get("content", "") for m in out["tool_messages"])


def test_unknown_tool_is_visible_and_degrades():
    state = _state()
    state["pending_tool_calls"] = [
        {"id": "c1", "name": "quiz_generator", "arguments": "{}"}
    ]
    frames: list[dict] = []

    out = asyncio.run(nodes.execute_tools_node(state, writer=frames.append))

    results = [f for f in frames if f["type"] == "tool_result"]
    assert results and results[-1]["ok"] is False
    assert any("未知工具" in m.get("content", "") for m in out["tool_messages"])


def test_single_round_call_cap_limits_parallel_tools(monkeypatch):
    fake_tool = _FakeProcessingTool("knowledge_explainer")
    monkeypatch.setattr(nodes.learning_tools, "knowledge_explainer", fake_tool)
    state = _state()
    state["pending_tool_calls"] = [
        {"id": f"c{i}", "name": "knowledge_explainer", "arguments": '{"concept": "A"}'}
        for i in range(4)
    ]
    frames: list[dict] = []

    out = asyncio.run(nodes.execute_tools_node(state, writer=frames.append))

    assert len(fake_tool.seen) == 2
    assert sum(1 for m in out["tool_messages"] if "调用过多" in m.get("content", "")) == 2


def test_force_final_round_gets_no_tools(monkeypatch):
    monkeypatch.setattr(
        nodes.learning_tools,
        "knowledge_explainer",
        _FakeProcessingTool("knowledge_explainer"),
    )
    fake_llm = _FakeLLM(
        [
            [("tool_calls", [{"id": "c1", "name": "knowledge_explainer", "arguments": '{"concept": "A"}'}])],
            [("tool_calls", [{"id": "c2", "name": "knowledge_explainer", "arguments": '{"concept": "A"}'}])],
            [("tool_calls", [{"id": "c3", "name": "knowledge_explainer", "arguments": '{"concept": "A"}'}])],
            [("text", "收尾 [1]。")],
        ]
    )
    monkeypatch.setattr(nodes, "_ingestion", _FakeIngestion())
    monkeypatch.setattr(nodes, "_llm", fake_llm)

    _run_graph(_state())

    assert fake_llm.tools_seen[-1] == []

def test_processing_tool_prompt_requires_evidence_even_when_empty(monkeypatch):
    captured: dict = {}

    class _FakeClient:
        def text(self, messages, session_id=None, deadline_at=None, stage=None):
            captured["prompt"] = messages[0]["content"]
            return "结果"

    monkeypatch.setattr(nodes.learning_tools, "_llm", _FakeClient())

    with nodes.learning_tools.tool_evidence(""):
        nodes.learning_tools.knowledge_explainer.invoke({"concept": "A"})

    assert "（本轮没有检索到任何片段）" in captured["prompt"]
    assert "资料未覆盖" in captured["prompt"]

def test_invalid_citations_are_dropped_at_stream(monkeypatch):
    monkeypatch.setattr(
        nodes, "_llm", _FakeLLM([[("text", "结论见 [E1]，另一处 [E9]。")]])
    )
    monkeypatch.setattr(
        nodes,
        "_ingestion",
        _FakeIngestion([{"doc_title": "讲义", "page_number": 1, "content": "原文"}]),
    )

    out = _run_graph(_state())

    assert out["final_response"] == "结论见 [E1]，另一处 。"
    assert out["invalid_citations"] == [9]


def test_bare_bracket_numbers_are_not_citations(monkeypatch):
    monkeypatch.setattr(
        nodes, "_llm", _FakeLLM([[("text", "1. 第一条\n2. 第二条 [1]")]])
    )
    monkeypatch.setattr(
        nodes,
        "_ingestion",
        _FakeIngestion([{"doc_title": "讲义", "page_number": 1, "content": "原文"}]),
    )

    out = _run_graph(_state())

    assert out["final_response"] == "1. 第一条\n2. 第二条 [1]"
    assert out["invalid_citations"] == []
