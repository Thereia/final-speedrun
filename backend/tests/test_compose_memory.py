"""compose_response 必须把助手回答写回 messages。

背景：这个节点原来只写 final_response 字段，从不回写 AIMessage。结果是
「同一 session 的追问」虽然能拿到上一轮的用户问题（HumanMessage 在 state 里），
但拿不到助手上一轮说过什么——多轮上下文是断的，模型会重复或自相矛盾。

这个 bug 不会让任何单轮测试失败，只有在多轮对话里才暴露，所以单独锁一条。
"""
import pytest
import asyncio
import json

import httpx
from langchain_core.messages import AIMessage, HumanMessage

from agent import nodes as nodes_mod
from llm.chat import ChatClient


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
    """流式分片格式（注意是 delta，不是 message）。"""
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
    """装一个会走流式路径的 ChatClient，并把原始请求体记下来。"""
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        sent.append(payload)
        half = len(reply) // 2
        lines = [
            "data: " + json.dumps(_chunk(reply[:half])),
            "data: " + json.dumps(_chunk(reply[half:])),
            # 真实端点会在末尾补一个 usage 分片，choices 是空数组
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
        "conversation_id": "conv-mem",
        "learning_path": "C",
        "messages": messages,
        "retrieved_context": [],
        "knowledge_points": ["进程调度"],
        "understanding_gaps": [],
        "exam_points": [],
        "selected_tools": ["knowledge_explainer"],
        "tool_results": [{"tool": "knowledge_explainer", "result": "工具产出的讲解内容"}],
        "user_preference": {},
        "final_response": "",
        "retry_count": 0,
    }


def test_compose_appends_assistant_message_to_state(monkeypatch):
    """本轮回答必须作为 AIMessage 追加进 messages，下一轮才看得到。"""
    _install_streaming_llm(monkeypatch, "这是本轮的回答")

    out = asyncio.run(nodes_mod.compose_response(_state([HumanMessage(content="第一问")])))

    assert out["final_response"] == "这是本轮的回答"
    roles = [m.type for m in out["messages"]]
    assert roles == ["human", "ai"], f"助手回答没有写回 messages：{roles}"
    assert out["messages"][-1].content == "这是本轮的回答"


def test_second_turn_sees_previous_assistant_answer(monkeypatch):
    """第二轮请求里必须能读到第一轮的助手回答，否则多轮上下文是断的。"""
    sent = _install_streaming_llm(monkeypatch, "第一轮的回答")

    first = asyncio.run(nodes_mod.compose_response(_state([HumanMessage(content="第一问")])))

    # 用户在第二轮继续追问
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


def test_empty_answer_does_not_append_message(monkeypatch):
    """模型返回空内容时不要塞一条空的 AIMessage 进去污染历史。"""
    _install_streaming_llm(monkeypatch, "")

    out = asyncio.run(nodes_mod.compose_response(_state([HumanMessage(content="问")])))

    assert [m.type for m in out["messages"]] == ["human"], out["messages"]


# 只依赖内存替身 / 纯函数，不连 PostgreSQL、Redis 或外部 LLM
pytestmark = pytest.mark.unit
