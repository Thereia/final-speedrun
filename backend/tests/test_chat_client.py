import json
import time

import pytest
import httpx

from exceptions import DeadlineExceeded, UpstreamError
from infra.llm import policy
from infra.llm.chat import ChatClient

HEADER = "x-opencode-session"


def _completion(content: str = "ok") -> dict:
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
    client, seen = _client()

    for _ in range(2):
        client.text(
            [{"role": "user", "content": "问"}],
            session_id="sess-A",
            deadline_at=time.monotonic() + 5, stage="chat",
        )

    assert seen == ["sess-A", "sess-A"]


def test_different_session_id_sends_different_header():
    client, seen = _client()

    for session_id in ("sess-A", "sess-B", "sess-A"):
        client.text(
            [{"role": "user", "content": "问"}],
            session_id=session_id,
            deadline_at=time.monotonic() + 5, stage="chat",
        )

    assert seen == ["sess-A", "sess-B", "sess-A"]


def test_no_header_when_session_id_missing():
    client, seen = _client()

    client.text([{"role": "user", "content": "无会话"}], deadline_at=time.monotonic() + 5, stage="chat")

    assert seen == [None]


def test_no_header_when_provider_does_not_need_one():
    client, seen = _client(session_header=None)

    client.text(
        [{"role": "user", "content": "官方端点"}],
        session_id="sess-A",
        deadline_at=time.monotonic() + 5, stage="chat",
    )

    assert seen == [None]


def test_json_call_also_carries_session_header():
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


pytestmark = pytest.mark.unit


@pytest.fixture
def sleeps(monkeypatch) -> list[float]:
    """退避不真睡：只记下「本该睡多久」（退避本身在 test_upstream_policy 里测）。"""
    recorded: list[float] = []
    monkeypatch.setattr(policy, "_sleep", recorded.append)
    return recorded


def _scripted_client(handler, **kwargs) -> ChatClient:
    return ChatClient(
        base_url="https://provider.invalid/v1",
        api_key="test-key",
        model="test-model",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        **kwargs,
    )


def _sequence_client(attempts: list, status: int = 500) -> ChatClient:

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        if len(attempts) < 3:
            return httpx.Response(status, json={"error": {"message": "boom"}})
        return httpx.Response(200, json=_completion("ok"))

    return _scripted_client(handler)


def test_text_retries_5xx_then_succeeds(sleeps):
    attempts: list[int] = []
    client = _sequence_client(attempts)

    assert (
        client.text(
            [{"role": "user", "content": "问"}], deadline_at=time.monotonic() + 10, stage="chat"
        )
        == "ok"
    )
    assert len(attempts) == 3
    assert len(sleeps) == 2


def test_text_gives_up_after_three_attempts(sleeps):
    attempts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        return httpx.Response(500, json={"error": {"message": "boom"}})

    client = _scripted_client(handler)

    with pytest.raises(UpstreamError) as raised:
        client.text([{"role": "user", "content": "问"}], deadline_at=time.monotonic() + 10, stage="chat")

    assert len(attempts) == 3
    assert raised.value.status_code == 503
    assert "chat" in str(raised.value.detail)
    assert "3 次" in str(raised.value.detail)


def test_text_does_not_retry_4xx(sleeps):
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
    seen_timeouts: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_timeouts.append(request.extensions["timeout"]["read"])
        return httpx.Response(200, json=_completion())

    client = _scripted_client(handler)

    client.text([{"role": "user", "content": "问"}], deadline_at=time.monotonic() + 2, stage="chat")

    assert len(seen_timeouts) == 1
    assert 0 < seen_timeouts[0] <= 2.0, f"请求 timeout={seen_timeouts[0]}s，预算 2s"


def _sse_tool_call_body() -> bytes:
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




def _sse_bytes(texts: list[str]) -> bytes:
    body = "".join(
        f"data: {json.dumps({'choices': [{'index': 0, 'delta': {'content': t}}]})}\n\n"
        for t in texts
    )
    return (body + "data: [DONE]\n\n").encode()


def test_stream_retries_before_the_first_token(sleeps):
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
    requests: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(1)
        time.sleep(0.2)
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

