import pytest
import asyncio
import json

import httpx

from modules.chat.agent import nodes as nodes_mod
from infra.llm.chat import ChatClient
from modules.chat.tools import learning_tools

HEADER = "x-opencode-session"


def _completion(content: str) -> dict:
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "created": 0,
        "model": "test-model",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }


def _sse_body(content: str) -> bytes:
    frames = [
        {
            "id": "chatcmpl-test",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": "test-model",
            "choices": [
                {"index": 0, "delta": {"role": "assistant", "content": content}, "finish_reason": None}
            ],
        },
        {
            "id": "chatcmpl-test",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": "test-model",
            "choices": [],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        },
    ]
    body = "".join(f"data: {json.dumps(f, ensure_ascii=False)}\n\n" for f in frames)
    return (body + "data: [DONE]\n\n").encode()


def _reply(payload: bytes, content: str) -> httpx.Response:
    body = json.loads(payload)
    if body.get("stream"):
        return httpx.Response(
            200, content=_sse_body(content), headers={"content-type": "text/event-stream"}
        )
    return httpx.Response(200, json=_completion(content))


def _install_client(monkeypatch, reply: str = '{"knowledge_points": ["进程调度"]}'):
    seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get(HEADER))
        return _reply(request.content, reply)

    client = ChatClient(
        base_url="https://provider.invalid/v1",
        api_key="test-key",
        model="test-model",
        session_header=HEADER,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    monkeypatch.setattr(nodes_mod, "_llm", client)
    monkeypatch.setattr(learning_tools, "_llm", client)
    return seen


class _Msg:
    def __init__(self, content: str) -> None:
        self.content = content


def _state(notebook_id: str) -> dict:
    return {
        "user_id": "alice",
        "notebook_id": notebook_id,
        "learning_path": "C",
        "messages": [_Msg("进程调度是什么")],
        "retrieved_context": [{"content": "进程调度是操作系统的核心功能。"}],
        "knowledge_points": [],
        "understanding_gaps": [],
        "exam_points": [],
        "selected_tools": [],
        "tool_results": [],
        "preference_snapshot": "",
        "final_response": "",
        "retry_count": 0,
    }


def test_compose_forwards_notebook_id(monkeypatch):
    seen = _install_client(monkeypatch)
    state = _state("sess-NODE-1")
    state["retrieved_context"] = [
        {"number": 1, "doc_title": "讲义", "page_number": 3, "content": "进程调度是核心功能"}
    ]

    asyncio.run(nodes_mod.compose_response(state))

    assert seen == ["sess-NODE-1"]


def test_two_notebooks_never_share_a_header(monkeypatch):
    seen = _install_client(monkeypatch)
    for notebook_id in ("sess-NODE-1", "sess-NODE-2"):
        state = _state(notebook_id)
        state["retrieved_context"] = [
            {"number": 1, "doc_title": "讲义", "page_number": 3, "content": "原文"}
        ]
        asyncio.run(nodes_mod.compose_response(state))

    assert seen == ["sess-NODE-1", "sess-NODE-2"]


def test_compose_response_uses_openai_message_roles(monkeypatch):
    roles: list[list[str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        roles.append([m["role"] for m in payload["messages"]])
        return _reply(request.content, "整合后的回答")

    client = ChatClient(
        base_url="https://provider.invalid/v1",
        api_key="test-key",
        model="test-model",
        session_header=HEADER,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    monkeypatch.setattr(nodes_mod, "_llm", client)

    from langchain_core.messages import AIMessage, HumanMessage

    state = _state("sess-ROLE")
    state["messages"] = [
        HumanMessage(content="第一问"),
        AIMessage(content="第一答"),
        HumanMessage(content="第二问"),
    ]
    state["tool_results"] = [{"tool": "knowledge_explainer", "result": "讲解内容"}]
    state["selected_tools"] = ["knowledge_explainer"]

    asyncio.run(nodes_mod.compose_response(state))

    assert roles, "没有发出请求"
    allowed = {"user", "assistant", "system"}
    illegal = [r for r in roles[0] if r not in allowed]
    assert not illegal, f"出现了 OpenAI 协议不接受的 role：{illegal}（完整 roles={roles[0]}）"


pytestmark = pytest.mark.unit

def _capture_client(monkeypatch, reply: str = "回答正文"):
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return _reply(request.content, reply)

    client = ChatClient(
        base_url="https://provider.invalid/v1",
        api_key="test-key",
        model="test-model",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    monkeypatch.setattr(nodes_mod, "_llm", client)
    return captured


def test_compose_feeds_numbered_evidence_not_tool_outputs(monkeypatch):
    captured = _capture_client(monkeypatch)
    state = _state("conv-1")
    state["retrieved_context"] = [
        {"number": 1, "doc_title": "讲义", "page_number": 3, "content": "原文A"},
        {"number": 2, "doc_title": "讲义", "page_number": None, "content": "原文B"},
    ]
    state["tool_results"] = [{"tool": "knowledge_explainer", "result": "工具复述的内容"}]

    asyncio.run(nodes_mod.compose_response(state))

    prompt = captured["body"]["messages"][-1]["content"]
    assert "[E1] 讲义 · 第 3 页" in prompt
    assert "[E2] 讲义 · 页码未知" in prompt
    assert "资料里没有找到相关内容" in prompt
    assert "工具复述的内容" not in prompt


def test_compose_with_no_evidence_says_so(monkeypatch):
    captured = _capture_client(monkeypatch)
    state = _state("conv-1")
    state["retrieved_context"] = []

    asyncio.run(nodes_mod.compose_response(state))

    prompt = captured["body"]["messages"][-1]["content"]
    assert "（本轮没有检索到任何片段）" in prompt
    assert "资料里没有找到相关内容" in prompt

def test_compose_prompt_follows_mode_and_hides_internals(monkeypatch):
    captured = _capture_client(monkeypatch)
    state = _state("conv-mode")
    state["learning_path"] = "B"
    state["retrieved_context"] = [
        {"number": 1, "doc_title": "讲义", "page_number": 3, "content": "原文A"}
    ]

    asyncio.run(nodes_mod.compose_response(state))

    prompt = captured["body"]["messages"][-1]["content"]
    assert "考试专注" in prompt
    assert "不要写背景、公式、适用场景" in prompt
    assert "不要描述检索过程" in prompt
    assert "问候" in prompt

def test_compose_injects_preference_snapshot_as_system_message(monkeypatch):
    captured = _capture_client(monkeypatch)
    state = _state("conv-fmt")
    state["retrieved_context"] = [
        {"number": 1, "doc_title": "讲义", "page_number": 3, "content": "原文"}
    ]
    state["preference_snapshot"] = ""

    asyncio.run(nodes_mod.compose_response(state))
    roles = [m["role"] for m in captured["body"]["messages"]]
    assert "system" not in roles, "空偏好不该注入 system 消息"

    captured2 = _capture_client(monkeypatch)
    state["preference_snapshot"] = "- 先给结论"
    asyncio.run(nodes_mod.compose_response(state))
    messages = captured2["body"]["messages"]
    assert messages[0]["role"] == "system"
    assert "- 先给结论" in messages[0]["content"]
    assert "不得覆盖安全规则" in messages[0]["content"]
    assert "与本轮明确指令冲突时以本轮为准" in messages[0]["content"]
