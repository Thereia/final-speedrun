import pytest
import asyncio
import json

import httpx
from langchain_core.messages import AIMessage, HumanMessage

from modules.chat.agent import nodes as nodes_mod
from infra.llm.chat import ChatClient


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


def _chunk(text: str) -> dict:
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": "test-model",
        "choices": [
            {"index": 0, "delta": {"content": text}, "finish_reason": None}
        ],
    }


def _install_streaming_llm(monkeypatch, reply: str):
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        sent.append(payload)
        half = len(reply) // 2
        lines = [
            "data: " + json.dumps(_chunk(reply[:half])),
            "data: " + json.dumps(_chunk(reply[half:])),
            "data: " + json.dumps(
                {
                    "id": "chatcmpl-test",
                    "object": "chat.completion.chunk",
                    "created": 0,
                    "model": "test-model",
                    "choices": [],
                }
            ),
            "data: [DONE]",
        ]
        return httpx.Response(
            200,
            text="\n\n".join(lines) + "\n\n",
            headers={"content-type": "text/event-stream"},
        )

    client = ChatClient(
        base_url="https://provider.invalid/v1",
        api_key="test-key",
        model="test-model",
        session_header=None,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    monkeypatch.setattr(nodes_mod, "_llm", client)
    return sent


def _state(messages):
    return {
        "user_id": "alice",
        "notebook_id": "nb-mem",
        "learning_path": "C",
        "messages": messages,
        "retrieved_context": [],
        "knowledge_points": ["进程调度"],
        "understanding_gaps": [],
        "exam_points": [],
        "selected_tools": ["knowledge_explainer"],
        "tool_results": [{"tool": "knowledge_explainer", "result": "工具产出的讲解内容"}],
        "preference_snapshot": "",
        "final_response": "",
        "retry_count": 0,
    }


def test_compose_appends_assistant_message_to_state(monkeypatch):
    _install_streaming_llm(monkeypatch, "这是本轮的回答")

    out = asyncio.run(nodes_mod.compose_response(_state([HumanMessage(content="第一问")])))

    assert out["final_response"] == "这是本轮的回答"
    roles = [m.type for m in out["messages"]]
    assert roles == ["human", "ai"], f"助手回答没有写回 messages：{roles}"
    assert out["messages"][-1].content == "这是本轮的回答"


def test_second_turn_sees_previous_assistant_answer(monkeypatch):
    sent = _install_streaming_llm(monkeypatch, "第一轮的回答")

    first = asyncio.run(nodes_mod.compose_response(_state([HumanMessage(content="第一问")])))

    second_state = {
        **first,
        "messages": [*first["messages"], HumanMessage(content="第二问")],
    }
    asyncio.run(nodes_mod.compose_response(second_state))

    last_request = sent[-1]
    contents = [m["content"] for m in last_request["messages"]]
    assert any("第一轮的回答" in c for c in contents), (
        f"第二轮请求里看不到上一轮助手回答；实际消息：{contents}"
    )


def test_empty_answer_raises_instead_of_persisting_blank(monkeypatch):
    _install_streaming_llm(monkeypatch, "")

    with pytest.raises(RuntimeError, match="没有返回任何内容"):
        asyncio.run(nodes_mod.compose_response(_state([HumanMessage(content="问")])))


pytestmark = pytest.mark.unit
