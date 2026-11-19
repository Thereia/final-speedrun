"""ChatClient 的会话级请求头行为。

接缝 = 发往 provider 的出网 HTTP 请求。用 httpx.MockTransport 在网络层拦截，
断言真实发出的头，不碰 ChatClient 的内部实现。
"""
import pytest
import httpx

from llm.chat import ChatClient

HEADER = "x-opencode-session"


def _completion(content: str = "ok") -> dict:
    """构造一个合法的 ChatCompletion 响应体。"""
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


def _client(session_header: str | None = HEADER):
    """造一个 ChatClient，网络层换成 MockTransport，并把发出的请求头收集起来。"""
    seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get(HEADER))
        return httpx.Response(200, json=_completion())

    client = ChatClient(
        base_url="https://provider.invalid/v1",
        api_key="test-key",
        model="test-model",
        session_header=session_header,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    return client, seen


def test_same_session_id_sends_same_header_on_every_call():
    """同一会话连续两次调用，provider 收到的会话头必须一致（才谈得上 prompt cache）。"""
    client, seen = _client()

    client.text([{"role": "user", "content": "第一问"}], session_id="sess-A")
    client.text([{"role": "user", "content": "第二问"}], session_id="sess-A")

    assert seen == ["sess-A", "sess-A"]


def test_different_session_id_sends_different_header():
    """两个并存的会话不能共用同一个头值，否则 provider 侧缓存会串味。"""
    client, seen = _client()

    client.text([{"role": "user", "content": "会话一的问"}], session_id="sess-A")
    client.text([{"role": "user", "content": "会话二的问"}], session_id="sess-B")
    client.text([{"role": "user", "content": "回到会话一"}], session_id="sess-A")

    assert seen == ["sess-A", "sess-B", "sess-A"]


def test_no_header_when_session_id_missing():
    """没传 session_id 时不能凭空造一个头，否则 provider 会把不同请求混作一谈。"""
    client, seen = _client()

    client.text([{"role": "user", "content": "无会话"}])

    assert seen == [None]


def test_no_header_when_provider_does_not_need_one():
    """未配置头名（例如官方 DeepSeek）时，即使有 session_id 也不注任何头。"""
    client, seen = _client(session_header=None)

    client.text([{"role": "user", "content": "官方端点"}], session_id="sess-A")

    assert seen == [None]


def test_json_call_also_carries_session_header():
    """json() 与 text() 走同一条会话约定，不能只有其中一条注头。"""
    seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get(HEADER))
        return httpx.Response(200, json=_completion('{"knowledge_points": ["进程调度"]}'))

    client = ChatClient(
        base_url="https://provider.invalid/v1",
        api_key="test-key",
        model="test-model",
        session_header=HEADER,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    result = client.json("提取知识点", session_id="sess-J")

    assert result == {"knowledge_points": ["进程调度"]}
    assert seen == ["sess-J"]


# 只依赖内存替身 / 纯函数，不连 PostgreSQL、Redis 或外部 LLM
pytestmark = pytest.mark.unit
