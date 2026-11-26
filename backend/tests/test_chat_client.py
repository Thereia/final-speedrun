"""ChatClient 的会话级请求头与「预算 / 重试」行为。

会话头那几条的接缝 = 发往 provider 的出网 HTTP 请求：用 httpx.MockTransport 在
网络层拦截，断言真实发出的头，不碰 ChatClient 的内部实现。

重试那几条的接缝 = **可观测的调用次数与抛出的异常类型**：重试现在由
`llm.policy` 统一持有，所以「三次为止」「4xx 不重试」「退避不越预算」都必须
在这里断言客户端的行为，而不是断言 policy 的内部算式。
"""
import json
import time

import pytest
import httpx

from exceptions import DeadlineExceeded, UpstreamError
from llm import policy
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

    for _ in range(2):
        client.text(
            [{"role": "user", "content": "问"}],
            session_id="sess-A",
            deadline_at=time.monotonic() + 5, stage="chat",
        )

    assert seen == ["sess-A", "sess-A"]


def test_different_session_id_sends_different_header():
    """两个并存的会话不能共用同一个头值，否则 provider 侧缓存会串味。"""
    client, seen = _client()

    for session_id in ("sess-A", "sess-B", "sess-A"):
        client.text(
            [{"role": "user", "content": "问"}],
            session_id=session_id,
            deadline_at=time.monotonic() + 5, stage="chat",
        )

    assert seen == ["sess-A", "sess-B", "sess-A"]


def test_no_header_when_session_id_missing():
    """没传 session_id 时不能凭空造一个头，否则 provider 会把不同请求混作一谈。"""
    client, seen = _client()

    client.text([{"role": "user", "content": "无会话"}], deadline_at=time.monotonic() + 5, stage="chat")

    assert seen == [None]


def test_no_header_when_provider_does_not_need_one():
    """未配置头名（例如官方 DeepSeek）时，即使有 session_id 也不注任何头。"""
    client, seen = _client(session_header=None)

    client.text(
        [{"role": "user", "content": "官方端点"}],
        session_id="sess-A",
        deadline_at=time.monotonic() + 5, stage="chat",
    )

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

    result = client.json(
        "提取知识点", session_id="sess-J", deadline_at=time.monotonic() + 5, stage="chat"
    )

    assert result == {"knowledge_points": ["进程调度"]}
    assert seen == ["sess-J"]


# 只依赖内存替身 / 纯函数，不连 PostgreSQL、Redis 或外部 LLM
pytestmark = pytest.mark.unit


@pytest.fixture
def sleeps(monkeypatch) -> list[float]:
    """退避不真睡：只记下「本该睡多久」（退避本身在 test_upstream_policy 里测）。"""
    recorded: list[float] = []
    monkeypatch.setattr(policy, "_sleep", recorded.append)
    return recorded


def _scripted_client(handler, **kwargs) -> ChatClient:
    """网络层换成按剧本回话的 MockTransport 的 ChatClient。"""
    return ChatClient(
        base_url="https://provider.invalid/v1",
        api_key="test-key",
        model="test-model",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        **kwargs,
    )


def _sequence_client(attempts: list, status: int = 500) -> ChatClient:
    """每次请求都记一笔；前两次按 status 失败，之后成功。"""

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        if len(attempts) < 3:
            return httpx.Response(status, json={"error": {"message": "boom"}})
        return httpx.Response(200, json=_completion("ok"))

    return _scripted_client(handler)


def test_text_retries_5xx_then_succeeds(sleeps):
    """5xx 是暂时性错误：重试到上限之前恢复就正常返回。"""
    attempts: list[int] = []
    client = _sequence_client(attempts)

    assert (
        client.text(
            [{"role": "user", "content": "问"}], deadline_at=time.monotonic() + 10, stage="chat"
        )
        == "ok"
    )
    assert len(attempts) == 3  # 首次 + 2 次重试（MAX_ATTEMPTS）
    assert len(sleeps) == 2


def test_text_gives_up_after_three_attempts(sleeps):
    """一直 5xx：三次请求为止，抛可读的 503（不是 SDK 异常族）。"""
    attempts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        return httpx.Response(500, json={"error": {"message": "boom"}})

    client = _scripted_client(handler)

    with pytest.raises(UpstreamError) as raised:
        client.text([{"role": "user", "content": "问"}], deadline_at=time.monotonic() + 10, stage="chat")

    assert len(attempts) == 3
    assert raised.value.status_code == 503
    # 「谁的调用、试了几次」要能写进给用户看的那句话
    assert "chat" in str(raised.value.detail)
    assert "3 次" in str(raised.value.detail)


def test_text_does_not_retry_4xx(sleeps):
    """4xx 是请求本身的问题：只发一次，原始 SDK 异常挂在 __cause__ 上。"""
    import openai

    attempts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        return httpx.Response(400, json={"error": {"message": "bad request"}})

    client = _scripted_client(handler)

    with pytest.raises(UpstreamError) as raised:
        client.text([{"role": "user", "content": "问"}], deadline_at=time.monotonic() + 10, stage="chat")

    assert len(attempts) == 1
    assert isinstance(raised.value.__cause__, openai.BadRequestError)
    assert sleeps == []


def test_text_retries_429_then_succeeds(sleeps):
    """429 是限流，属于可重试；恢复后正常返回。"""
    attempts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        if len(attempts) == 1:
            return httpx.Response(429, json={"error": {"message": "slow down"}})
        return httpx.Response(200, json=_completion("ok"))

    client = _scripted_client(handler)

    assert (
        client.text(
            [{"role": "user", "content": "问"}], deadline_at=time.monotonic() + 10, stage="chat"
        )
        == "ok"
    )
    assert len(attempts) == 2


def test_retry_exhaustion_raises_upstream_error(sleeps):
    """重试用尽抛 503：改前抛 openai.APIStatusError，业务层只能靠模块名猜分类。"""
    import openai

    attempts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        return httpx.Response(503, json={"error": {"message": "unavailable"}})

    client = _scripted_client(handler)

    with pytest.raises(UpstreamError) as raised:
        client.text([{"role": "user", "content": "问"}], deadline_at=time.monotonic() + 10, stage="chat")

    assert len(attempts) == 3
    assert isinstance(raised.value.__cause__, openai.APIStatusError)


def test_empty_choices_is_retried_as_a_shape_error(sleeps):
    """上游回了个没有 choices 的响应：当成形状错误再试，三次都不对才是 503。

    改前这里会在 `choices[0]` 抛 IndexError → 500，用户看到「内部错误」。
    """
    attempts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        return httpx.Response(200, json={**_completion(), "choices": []})

    client = _scripted_client(handler)

    with pytest.raises(UpstreamError) as raised:
        client.text([{"role": "user", "content": "问"}], deadline_at=time.monotonic() + 10, stage="chat")

    assert len(attempts) == 3
    assert "choices" in str(raised.value.detail)


def test_budget_already_gone_sends_no_request(sleeps):
    """预算在调用前就没了：一次请求都不发（发出去只是白烧钱）。"""
    attempts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        return httpx.Response(200, json=_completion())

    client = _scripted_client(handler)

    with pytest.raises(DeadlineExceeded):
        client.text(
            [{"role": "user", "content": "问"}], deadline_at=time.monotonic() - 1, stage="chat"
        )

    assert attempts == []


def test_backoff_does_not_sleep_past_the_budget(sleeps):
    """剩余 100ms、退避要 0.5s+：不睡，直接抛 504（用户不该白等一个退避）。"""
    attempts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        return httpx.Response(503, json={"error": {"message": "boom"}})

    client = _scripted_client(handler)

    with pytest.raises(DeadlineExceeded):
        client.text(
            [{"role": "user", "content": "问"}], deadline_at=time.monotonic() + 0.1, stage="chat"
        )

    assert len(attempts) == 1
    assert sleeps == []


def test_request_timeout_follows_the_remaining_budget(sleeps):
    """每次请求都带与预算对齐的 timeout：卡在 socket 读上的那一次也有上界。

    改前 SDK 用的是 CHAT_TIMEOUT（读写 300s），预算对那次读完全无效。
    """
    seen_timeouts: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        # httpx 把本次请求的 timeout 放进 extensions（不是请求头）
        seen_timeouts.append(request.extensions["timeout"]["read"])
        return httpx.Response(200, json=_completion())

    client = _scripted_client(handler)

    client.text([{"role": "user", "content": "问"}], deadline_at=time.monotonic() + 2, stage="chat")

    assert len(seen_timeouts) == 1
    assert 0 < seen_timeouts[0] <= 2.0, f"请求 timeout={seen_timeouts[0]}s，预算 2s"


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

    client = _scripted_client(handler)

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
            deadline_at=time.monotonic() + 10, stage="chat",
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

    client = _scripted_client(handler)

    events = list(
        client.stream_with_tools(
            [{"role": "user", "content": "hi"}],
            [{"type": "function", "function": {"name": "noop", "parameters": {}}}],
            deadline_at=time.monotonic() + 10, stage="chat",
        )
    )

    assert events == [("text", "你"), ("text", "好")]


# --------------------------------------------------------------------------
# 流式：首字前可重试，首字后不能重放
# --------------------------------------------------------------------------


def _sse_bytes(texts: list[str]) -> bytes:
    body = "".join(
        f"data: {json.dumps({'choices': [{'index': 0, 'delta': {'content': t}}]})}\n\n"
        for t in texts
    )
    return (body + "data: [DONE]\n\n").encode()


def test_stream_retries_before_the_first_token(sleeps):
    """首字前 429 两次后成功：一共 3 次请求，正文完整且不重复。

    改前红：`stream_with_tools` 一次都不重试，第一片就是 429 时整轮立刻失败，
    而这期间用户一个字都没看到——这段时间重试不增加任何用户可见的副作用。
    """
    attempts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        if len(attempts) < 3:
            return httpx.Response(429, json={"error": {"message": "slow down"}})
        return httpx.Response(
            200,
            content=_sse_bytes(["你", "好"]),
            headers={"content-type": "text/event-stream"},
        )

    client = _scripted_client(handler)
    events = list(
        client.stream_with_tools(
            [{"role": "user", "content": "hi"}],
            [],
            deadline_at=time.monotonic() + 10, stage="chat",
        )
    )

    assert len(attempts) == 3
    assert events == [("text", "你"), ("text", "好")]
    assert len(sleeps) == 2


def test_stream_does_not_replay_after_the_first_token(sleeps):
    """首字之后连接断掉：只发一次请求、已吐出的字不重复、抛可读的 503。"""
    attempts: list[int] = []

    def broken_body():
        yield f"data: {json.dumps({'choices': [{'index': 0, 'delta': {'content': '半截'}}]})}\n\n".encode()
        raise httpx.ReadError("连接中断")

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        return httpx.Response(
            200,
            content=broken_body(),
            headers={"content-type": "text/event-stream"},
        )

    client = _scripted_client(handler)

    events: list[tuple[str, object]] = []
    with pytest.raises(UpstreamError):
        for event in client.stream_with_tools(
            [{"role": "user", "content": "hi"}],
            [],
            deadline_at=time.monotonic() + 10, stage="chat",
        ):
            events.append(event)

    assert len(attempts) == 1, "首字之后不许重放：重放会让界面上出现两遍同一句话"
    assert events == [("text", "半截")]


def test_stream_stops_when_the_first_token_budget_is_gone(sleeps):
    """首字预算在第 1 次尝试期间用光：不再发第 2 次请求，抛 504。"""
    requests: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(1)
        time.sleep(0.2)  # 把预算吃掉
        return httpx.Response(503, json={"error": {"message": "boom"}})

    client = _scripted_client(handler)

    with pytest.raises(DeadlineExceeded):
        list(
            client.stream_with_tools(
                [{"role": "user", "content": "hi"}],
                [],
                deadline_at=time.monotonic() + 0.15, stage="chat",
            )
        )

    assert len(requests) == 1
    assert sleeps == []

