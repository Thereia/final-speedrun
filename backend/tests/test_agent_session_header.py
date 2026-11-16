"""Agent 节点把 state["session_id"] 传到出网请求的会话头。

接缝同样在网络层：把节点内部的 ChatClient 换成真实实例 + MockTransport，
断言节点执行后 provider 实际收到的头。不 mock 节点逻辑本身。
"""
import httpx

from agent import nodes as nodes_mod
from llm.chat import ChatClient
from tools import learning_tools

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


def _install_client(monkeypatch, reply: str = '{"knowledge_points": ["进程调度"]}'):
    seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get(HEADER))
        return httpx.Response(200, json=_completion(reply))

    client = ChatClient(
        base_url="https://provider.invalid/v1",
        api_key="test-key",
        model="test-model",
        session_header=HEADER,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    # 节点与工具各自持有模块级 client，两处都要换掉才测得全
    monkeypatch.setattr(nodes_mod, "_llm", client)
    monkeypatch.setattr(learning_tools, "_llm", client)
    return seen


class _Msg:
    def __init__(self, content: str) -> None:
        self.content = content


def _state(session_id: str) -> dict:
    return {
        "user_id": "alice",
        "session_id": session_id,
        "learning_path": "C",
        "document_ids": None,
        "messages": [_Msg("进程调度是什么")],
        "retrieved_context": [{"content": "进程调度是操作系统的核心功能。"}],
        "knowledge_points": [],
        "understanding_gaps": [],
        "exam_points": [],
        "selected_tools": [],
        "tool_results": [],
        "user_preference": {},
        "final_response": "",
        "retry_count": 0,
    }


def test_extract_knowledge_points_forwards_state_session_id(monkeypatch):
    """节点拿到的 state['session_id'] 必须真的出现在发给 provider 的头上。"""
    seen = _install_client(monkeypatch)

    nodes_mod.extract_knowledge_points(_state("sess-NODE-1"))

    assert seen == ["sess-NODE-1"]


def test_two_conversations_never_share_a_header(monkeypatch):
    """同一份代码跑两个会话，出网头必须跟着 state 走，不能粘住上一个会话。"""
    seen = _install_client(monkeypatch)

    nodes_mod.extract_knowledge_points(_state("sess-NODE-1"))
    nodes_mod.extract_knowledge_points(_state("sess-NODE-2"))

    assert seen == ["sess-NODE-1", "sess-NODE-2"]


def test_tools_inherit_the_session_of_the_running_turn(monkeypatch):
    """execute_tools 里调用的工具，其 LLM 请求也要带上当前会话头。

    工具是 LangChain @tool，schema 会暴露给模型，不能把 session_id 做成参数，
    所以走模块内 ContextVar：在 execute_tools 同一线程里 set，工具里 get。
    """
    seen = _install_client(monkeypatch, reply="类比：进程调度像调度员派活")

    state = _state("sess-TOOL-1")
    state["knowledge_points"] = ["进程调度"]
    state["selected_tools"] = ["analogy_generator"]

    nodes_mod.execute_tools(state)

    assert seen == ["sess-TOOL-1"], f"工具调用未带会话头，实际收到 {seen}"
