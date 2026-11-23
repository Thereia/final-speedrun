"""ChatClient 的会话级请求头行为。

接缝 = 发往 provider 的出网 HTTP 请求。用 httpx.MockTransport 在网络层拦截，
断言真实发出的头，不碰 ChatClient 的内部实现。
"""
import json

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

def _retry_client(attempts: list[int], status: int):
    """每次请求都记一笔；前两次按 status 失败，之后成功。"""

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        if len(attempts) < 3:
            return httpx.Response(status, json={"error": {"message": "boom"}})
        return httpx.Response(200, json=_completion("ok"))

    return ChatClient(
        base_url="https://provider.invalid/v1",
        api_key="test-key",
        model="test-model",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        retry_backoff=(0.0, 0.0),
        retry_jitter=0.0,
    )


def test_text_retries_5xx_then_succeeds():
    """5xx 是暂时性错误：重试到上限之前恢复就正常返回。"""
    attempts: list[int] = []
    client = _retry_client(attempts, 500)

    assert client.text([{"role": "user", "content": "问"}]) == "ok"
    assert len(attempts) == 3  # 首次 + 2 次重试


def test_text_gives_up_after_two_retries():
    """一直 5xx：最多三次请求，然后把错误抛给上层（由执行器记失败）。"""
    attempts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        return httpx.Response(500, json={"error": {"message": "boom"}})

    client = ChatClient(
        base_url="https://provider.invalid/v1",
        api_key="test-key",
        model="test-model",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        retry_backoff=(0.0, 0.0),
        retry_jitter=0.0,
    )

    with pytest.raises(Exception):
        client.text([{"role": "user", "content": "问"}])
    assert len(attempts) == 3


def test_stream_does_not_retry():
    """流式一旦开始就不能重放：失败只发一次请求，由上层记失败。"""
    attempts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        return httpx.Response(500, json={"error": {"message": "boom"}})

    client = ChatClient(
        base_url="https://provider.invalid/v1",
        api_key="test-key",
        model="test-model",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        retry_backoff=(0.0, 0.0),
        retry_jitter=0.0,
    )

    with pytest.raises(Exception):
        list(client.stream([{"role": "user", "content": "问"}]))
    assert len(attempts) == 1

def test_text_does_not_retry_4xx():
    """4xx 是请求本身的问题：只发一次，且原始异常类型不变。"""
    import openai

    attempts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        return httpx.Response(400, json={"error": {"message": "bad request"}})

    client = ChatClient(
        base_url="https://provider.invalid/v1",
        api_key="test-key",
        model="test-model",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        retry_backoff=(0.0, 0.0),
        retry_jitter=0.0,
    )

    with pytest.raises(openai.BadRequestError):
        client.text([{"role": "user", "content": "问"}])
    assert len(attempts) == 1


def test_text_retries_429_then_succeeds():
    """429 是限流，属于可重试；恢复后正常返回。"""
    attempts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        if len(attempts) == 1:
            return httpx.Response(429, json={"error": {"message": "slow down"}})
        return httpx.Response(200, json=_completion("ok"))

    client = ChatClient(
        base_url="https://provider.invalid/v1",
        api_key="test-key",
        model="test-model",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        retry_backoff=(0.0, 0.0),
        retry_jitter=0.0,
    )

    assert client.text([{"role": "user", "content": "问"}]) == "ok"
    assert len(attempts) == 2


def test_retry_exhaustion_raises_original_error_type():
    """重试用尽抛的是原始 APIStatusError，不是 RuntimeError（否则错误码会变成 internal）。"""
    import openai

    attempts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        return httpx.Response(503, json={"error": {"message": "unavailable"}})

    client = ChatClient(
        base_url="https://provider.invalid/v1",
        api_key="test-key",
        model="test-model",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        retry_backoff=(0.0, 0.0),
        retry_jitter=0.0,
    )

    with pytest.raises(openai.APIStatusError):
        client.text([{"role": "user", "content": "问"}])
    assert len(attempts) == 3

def _sse_tool_call_body() -> bytes:
    """两片工具调用参数：必须按 index 拼起来（第一片带 id/name，第二片只带参数）。"""
    chunks = [
        {
            "id": "chatcmpl-tool",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": "test-model",
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call-1",
                                "type": "function",
                                "function": {
                                    "name": "search_evidence",
                                    "arguments": '{"query": "进程',
                                },
                            }
                        ]
                    },
                    "finish_reason": None,
                }
            ],
        },
        {
            "id": "chatcmpl-tool",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": "test-model",
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "tool_calls": [
                            {"index": 0, "function": {"arguments": '调度"}'}}
                        ]
                    },
                    "finish_reason": "tool_calls",
                }
            ],
        },
    ]
    body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks)
    return (body + "data: [DONE]\n\n").encode()


def test_stream_with_tools_accumulates_tool_call_arguments():
    """工具调用是分片到达的：必须按 index 聚合，不能拿半截参数去执行。"""
    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert payload["tools"], "没有把工具定义发给 provider"
        return httpx.Response(
            200,
            content=_sse_tool_call_body(),
            headers={"content-type": "text/event-stream"},
        )

    client = ChatClient(
        base_url="https://provider.invalid/v1",
        api_key="test-key",
        model="test-model",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    events = list(
        client.stream_with_tools(
            [{"role": "user", "content": "进程调度"}],
            [
                {
                    "type": "function",
                    "function": {
                        "name": "search_evidence",
                        "parameters": {"type": "object", "properties": {}},
                    },
                }
            ],
        )
    )

    kinds = [kind for kind, _ in events]
    assert kinds == ["tool_calls"]
    calls = events[0][1]
    assert calls[0]["id"] == "call-1"
    assert calls[0]["name"] == "search_evidence"
    assert json.loads(calls[0]["arguments"]) == {"query": "进程调度"}


def test_stream_with_tools_yields_text_incrementally():
    """没有工具调用时，正文仍按块产出，调用方能逐字渲染。"""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=(
                'data: {"choices":[{"index":0,"delta":{"content":"你"}}]}\n\n'
                'data: {"choices":[{"index":0,"delta":{"content":"好"}}]}\n\n'
                "data: [DONE]\n\n"
            ).encode(),
            headers={"content-type": "text/event-stream"},
        )

    client = ChatClient(
        base_url="https://provider.invalid/v1",
        api_key="test-key",
        model="test-model",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    events = list(
        client.stream_with_tools(
            [{"role": "user", "content": "hi"}],
            [{"type": "function", "function": {"name": "noop", "parameters": {}}}],
        )
    )

    assert events == [("text", "你"), ("text", "好")]
