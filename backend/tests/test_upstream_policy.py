
from __future__ import annotations

import json
import time

import httpx
import pytest

from exceptions import AppException, DeadlineExceeded, UpstreamError
from infra.llm import policy

URL = "https://open.bigmodel.cn/api/paas/v4/embeddings"


def _status_error(status: int, family: str = "zhipuai") -> Exception:
    request = httpx.Request("POST", URL)
    response = httpx.Response(status, request=request)
    if family == "openai":
        import openai

        if status == 429:
            return openai.RateLimitError(
                message="限流", response=response, body=None
            )
        if status >= 500:
            return openai.InternalServerError(
                message=f"HTTP {status}", response=response, body=None
            )
        return openai.APIStatusError(
            message=f"HTTP {status}", response=response, body=None
        )
    from zhipuai import APIInternalError, APIReachLimitError, APIRequestFailedError

    if status == 429:
        return APIReachLimitError(message="限流", response=response)
    if status >= 500:
        return APIInternalError(message=f"HTTP {status}", response=response)
    return APIRequestFailedError(message=f"HTTP {status}", response=response)


@pytest.fixture
def sleeps(monkeypatch) -> list[float]:
    """退避不真睡：只记下「本该睡多久」。"""
    recorded: list[float] = []
    monkeypatch.setattr(policy, "_sleep", recorded.append)
    return recorded




def test_upstream_errors_are_readable_5xx_not_raw_sdk_errors():
    assert issubclass(UpstreamError, AppException)
    assert UpstreamError().status_code == 503
    assert issubclass(DeadlineExceeded, AppException)
    assert DeadlineExceeded().status_code == 504
    assert not issubclass(DeadlineExceeded, UpstreamError)


@pytest.mark.parametrize("family", ["zhipuai", "openai"])
@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_classify_retries_rate_limit_and_server_errors(status, family):
    assert policy.classify(_status_error(status, family)) == policy.RETRY


@pytest.mark.parametrize("family", ["zhipuai", "openai"])
@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
def test_classify_does_not_retry_other_4xx(status, family):
    assert policy.classify(_status_error(status, family)) == policy.FATAL


def test_classify_retries_connection_and_timeout_errors():
    from openai import APITimeoutError as OpenAITimeoutError
    from zhipuai import APITimeoutError as ZhipuTimeoutError

    request = httpx.Request("POST", URL)
    assert policy.classify(OpenAITimeoutError(request=request)) == policy.RETRY
    assert policy.classify(ZhipuTimeoutError(request)) == policy.RETRY
    assert policy.classify(httpx.ConnectError("boom")) == policy.RETRY
    assert policy.classify(TimeoutError("boom")) == policy.RETRY


def test_classify_does_not_retry_unknown_errors():
    assert policy.classify(ValueError("bad shape")) == policy.FATAL




def test_success_returns_without_retrying(sleeps):
    calls: list[int] = []

    def fn():
        calls.append(1)
        return "ok"

    result = policy.call_with_policy(
        fn, deadline_at=None, stage="test", validate=lambda value: None
    )

    assert result == "ok"
    assert calls == [1]
    assert sleeps == []


def test_non_retryable_error_fails_on_the_first_attempt(sleeps):
    calls: list[int] = []
    original = _status_error(400)

    def fn():
        calls.append(1)
        raise original

    with pytest.raises(UpstreamError) as raised:
        policy.call_with_policy(fn, deadline_at=None, stage="embedding")

    assert calls == [1]
    assert sleeps == []
    assert raised.value.status_code == 503
    assert "embedding" in str(raised.value.detail)
    assert raised.value.__cause__ is original


def test_retryable_error_is_retried_three_times_then_reported(sleeps):
    calls: list[int] = []

    def fn():
        calls.append(1)
        raise _status_error(503)

    with pytest.raises(UpstreamError):
        policy.call_with_policy(fn, deadline_at=None, stage="embedding")

    assert len(calls) == policy.MAX_ATTEMPTS == 3
    assert len(sleeps) == 2
    assert 0.5 <= sleeps[0] <= 0.5 + policy.BACKOFF_JITTER_S
    assert 1.0 <= sleeps[1] <= 1.0 + policy.BACKOFF_JITTER_S


def test_retryable_error_recovers(sleeps):
    calls: list[int] = []

    def fn():
        calls.append(1)
        if len(calls) < 3:
            raise _status_error(429)
        return len(calls)

    assert policy.call_with_policy(fn, deadline_at=None, stage="embedding") == 3
    assert len(calls) == 3
    assert len(sleeps) == 2




def test_validate_failure_is_retried_and_reported_readably():
    calls: list[int] = []

    def fn():
        calls.append(1)
        return SimpleBatch(count=1)

    def validate(batch):
        if batch.count != 2:
            raise ValueError(f"返回 {batch.count} 条，期望 2 条")

    with pytest.raises(UpstreamError) as raised:
        policy.call_with_policy(fn, deadline_at=None, stage="embedding", validate=validate)

    assert len(calls) == 3
    detail = str(raised.value.detail)
    assert "1 条" in detail and "2 条" in detail


class SimpleBatch:
    def __init__(self, count: int) -> None:
        self.count = count




def test_no_attempt_is_made_when_the_budget_is_already_gone(sleeps):
    calls: list[int] = []

    def fn():
        calls.append(1)
        return "ok"

    with pytest.raises(DeadlineExceeded):
        policy.call_with_policy(
            fn, deadline_at=time.monotonic() - 1, stage="embedding"
        )

    assert calls == []


def test_backoff_does_not_sleep_past_the_deadline(sleeps):
    calls: list[int] = []

    def fn():
        calls.append(1)
        raise _status_error(503)

    with pytest.raises(DeadlineExceeded) as raised:
        policy.call_with_policy(
            fn, deadline_at=time.monotonic() + 0.1, stage="embedding"
        )

    assert calls == [1]
    assert sleeps == [], "先睡了再抛：用户会白等一个退避"
    assert "退避" in str(raised.value.detail)


def test_remaining_budget_is_rechecked_before_every_attempt(monkeypatch, sleeps):
    monkeypatch.setattr(policy, "BACKOFF_BASE_S", 0.0)
    monkeypatch.setattr(policy, "BACKOFF_JITTER_S", 0.0)
    calls: list[int] = []

    def fn():
        calls.append(1)
        time.sleep(0.06)
        raise _status_error(503)

    with pytest.raises(DeadlineExceeded):
        policy.call_with_policy(
            fn, deadline_at=time.monotonic() + 0.1, stage="embedding"
        )

    assert len(calls) == 2, f"预算耗尽后还多发了一次调用（实际发了 {len(calls)} 次）"




@pytest.fixture
def records():
    """装一个观测点收集记录，用完摘掉（别把别的用例的调用也记进来）。"""
    collected: list[dict] = []
    policy.set_listener(collected.append)
    try:
        yield collected
    finally:
        policy.set_listener(None)


def test_listener_sees_every_attempt_and_does_not_change_the_result(records, sleeps):
    calls: list[int] = []

    def fn():
        calls.append(1)
        if len(calls) < 3:
            raise _status_error(429)
        return "ok"

    result = policy.call_with_policy(
        fn, deadline_at=time.monotonic() + 5, stage="embedding"
    )

    assert result == "ok"
    attempts = [r for r in records if r["kind"] == policy.KIND_ATTEMPT]
    assert [r["attempt"] for r in attempts] == [1, 2, 3]
    assert [r["outcome"] for r in attempts] == ["error", "error", "ok"]
    assert [r["retried"] for r in attempts] == [True, True, False]
    for record in attempts:
        assert record["stage"] == "embedding"
        assert record["duration_ms"] >= 0
        assert record["deadline_remaining_ms"] > 0


def test_listener_sees_the_fatal_attempt(records, sleeps):

    def fn():
        raise _status_error(400)

    with pytest.raises(UpstreamError):
        policy.call_with_policy(fn, deadline_at=None, stage="chat")

    assert [r["outcome"] for r in records] == ["fatal"]
    assert records[0]["retried"] is False


def test_a_broken_listener_never_breaks_the_call():

    def boom(_record):
        raise RuntimeError("观测点坏了")

    policy.set_listener(boom)
    try:
        assert policy.call_with_policy(lambda: "ok", deadline_at=None, stage="test") == "ok"
    finally:
        policy.set_listener(None)
