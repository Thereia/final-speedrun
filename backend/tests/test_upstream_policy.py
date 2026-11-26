"""`llm.policy`：一次外部调用的 deadline、分类、退避与异常出口。

接缝 = `call_with_policy` 的**对外行为**：调了几次、睡没睡、抛的是哪种可读异常。
不测内部实现（退避算式改了只该影响延迟，不该影响这些断言）。

纯内存用例：`fn` 都是本文件里的假函数，一条网络请求都不发。
"""

from __future__ import annotations

import json
import time

import httpx
import pytest

from exceptions import AppException, DeadlineExceeded, UpstreamError
from llm import policy

URL = "https://open.bigmodel.cn/api/paas/v4/embeddings"


def _status_error(status: int, family: str = "zhipuai") -> Exception:
    """带状态码的异常：openai / 智谱的 APIStatusError 都是这个形状。

    两族各造一遍是刻意的：难度校验从智谱 SDK 换到 ChatClient（openai SDK）之后，
    异常族跟着换，而分类结果必须不变。只造一族的话「换了 SDK 但分类不变」
    这句话没有任何证据（docs/spec-r15-unified-model-calls.md §2.6）。
    """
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


# --------------------------------------------------------------------------
# 异常类型与错误分类
# --------------------------------------------------------------------------


def test_upstream_errors_are_readable_5xx_not_raw_sdk_errors():
    """两个新异常都是 AppException（会被中间件渲染），且状态码分得开。"""
    assert issubclass(UpstreamError, AppException)
    assert UpstreamError().status_code == 503
    assert issubclass(DeadlineExceeded, AppException)
    assert DeadlineExceeded().status_code == 504
    # 「上游回错了」和「我们没时间了」不是同一件事，别做成继承关系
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
    """连接/超时与状态码无关，一律值得再试（两种 SDK 与裸 httpx 都认）。"""
    from openai import APITimeoutError as OpenAITimeoutError
    from zhipuai import APITimeoutError as ZhipuTimeoutError

    request = httpx.Request("POST", URL)
    assert policy.classify(OpenAITimeoutError(request=request)) == policy.RETRY
    assert policy.classify(ZhipuTimeoutError(request)) == policy.RETRY
    assert policy.classify(httpx.ConnectError("boom")) == policy.RETRY
    assert policy.classify(TimeoutError("boom")) == policy.RETRY


def test_classify_does_not_retry_unknown_errors():
    """认不出来的异常不重试：重试三次只会把故障时间拉长三倍。"""
    assert policy.classify(ValueError("bad shape")) == policy.FATAL


# --------------------------------------------------------------------------
# 重试 / 不重试
# --------------------------------------------------------------------------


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
    """4xx：只发一次，抛 503，且原始异常还挂在 __cause__ 上（栈不被吞）。"""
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
    """一直 5xx：三次为止，退避两次，最后是可读的 503。"""
    calls: list[int] = []

    def fn():
        calls.append(1)
        raise _status_error(503)

    with pytest.raises(UpstreamError):
        policy.call_with_policy(fn, deadline_at=None, stage="embedding")

    assert len(calls) == policy.MAX_ATTEMPTS == 3
    assert len(sleeps) == 2
    # 指数退避 + 抖动：0.5s、1s（各带 0~0.3s 抖动），不是一个固定值
    assert 0.5 <= sleeps[0] <= 0.5 + policy.BACKOFF_JITTER_S
    assert 1.0 <= sleeps[1] <= 1.0 + policy.BACKOFF_JITTER_S


def test_retryable_error_recovers(sleeps):
    """第二次成功：结果照常返回，不把已经好的调用判成失败。"""
    calls: list[int] = []

    def fn():
        calls.append(1)
        if len(calls) < 3:
            raise _status_error(429)
        return len(calls)

    assert policy.call_with_policy(fn, deadline_at=None, stage="embedding") == 3
    assert len(calls) == 3
    assert len(sleeps) == 2


# --------------------------------------------------------------------------
# 形状校验
# --------------------------------------------------------------------------


def test_validate_failure_is_retried_and_reported_readably():
    """形状不对（少返条数）与空正文同级：值得再试，三次都不对才失败。"""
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


# --------------------------------------------------------------------------
# deadline：绝对预算，退避不许越过它
# --------------------------------------------------------------------------


def test_no_attempt_is_made_when_the_budget_is_already_gone(sleeps):
    """预算在调用前就没了：一次都不发（发出去只是白烧钱）。"""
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
    """剩余 100ms、退避要 0.5s+：直接抛，不许先睡再抛。"""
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
    """每次调用前都重新算剩余：前一次把预算吃掉后，下一次不再发。

    退避设成 0（不打扰这条断言），让「预算被吃掉」成为唯一原因。
    """
    monkeypatch.setattr(policy, "BACKOFF_BASE_S", 0.0)
    monkeypatch.setattr(policy, "BACKOFF_JITTER_S", 0.0)
    calls: list[int] = []

    def fn():
        calls.append(1)
        time.sleep(0.06)  # 每次调用都在消耗预算
        raise _status_error(503)

    with pytest.raises(DeadlineExceeded):
        policy.call_with_policy(
            fn, deadline_at=time.monotonic() + 0.1, stage="embedding"
        )

    assert len(calls) == 2, f"预算耗尽后还多发了一次调用（实际发了 {len(calls)} 次）"


# --------------------------------------------------------------------------
# 观测点：每次尝试一条记录（预算数字的唯一实测来源）
# --------------------------------------------------------------------------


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
    """429 两次后成功：三条 attempt 记录，且返回值与不装观测点时一模一样。"""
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
        # 时长与剩余预算是「210s / 150s / 120s 该给多少」的实测依据
        assert record["duration_ms"] >= 0
        assert record["deadline_remaining_ms"] > 0


def test_listener_sees_the_fatal_attempt(records, sleeps):
    """不可重试的错误也记一条：否则「一次 4xx 直接失败」在数据里是不存在的。"""

    def fn():
        raise _status_error(400)

    with pytest.raises(UpstreamError):
        policy.call_with_policy(fn, deadline_at=None, stage="chat")

    assert [r["outcome"] for r in records] == ["fatal"]
    assert records[0]["retried"] is False


def test_a_broken_listener_never_breaks_the_call():
    """观测点自己抛异常：调用照常返回，只是少一条日志。"""

    def boom(_record):
        raise RuntimeError("观测点坏了")

    policy.set_listener(boom)
    try:
        assert policy.call_with_policy(lambda: "ok", deadline_at=None, stage="test") == "ok"
    finally:
        policy.set_listener(None)


# --------------------------------------------------------------------------
# 调用方：难度校验（GLM）也走同一套边界
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_glm_verification_goes_through_the_boundary(monkeypatch, sleeps):
    """难度校验走 ChatClient：429 两次后照样拿到结论，且带预算与 stage。

    改前 `_verify_difficulty_by_glm` 直接 `client.chat.completions.create(...)`，
    网关一限流这道题立刻判失败（错误还是 SDK 的异常族）。改后它和问答链路同一个
    客户端：分类、退避、预算、形状校验都在客户端里，服务层不再自己包 policy。
    """
    from llm.chat import ChatClient
    from services import quiz_generation_service as quiz_module

    attempts: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(json.loads(request.content))
        if len(attempts) < 3:
            return httpx.Response(429, json={"error": {"message": "限流"}})
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "created": 0,
                "model": "glm-4",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "medium"},
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    client = ChatClient(
        base_url="https://provider.invalid/v1",
        api_key="test-key",
        model="glm-4",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    monkeypatch.setattr(quiz_module, "_glm_verify_client", lambda: client)

    verified = await quiz_module.QuizGenerationService()._verify_difficulty_by_glm(
        difficulty="medium", question="时间片轮转在什么情况下退化？"
    )

    assert verified == "medium"
    assert len(attempts) == 3
    assert len(sleeps) == 2
    # 校验调用的形状不变：同一个模型名、同样的采样参数、短输出
    assert attempts[0]["model"] == "glm-4"
    assert attempts[0]["max_tokens"] == 50
    assert attempts[0]["temperature"] == 0.3


def test_glm_verify_client_keeps_the_zhipu_endpoint(monkeypatch):
    """难度校验的装配：智谱官方端点 + glm-4。

    为什么不是 `get_chat_client()` + `model="glm-4"`：那个端点可能是转发通道，
    不一定有 glm-4；而校验打的是智谱官方端点，换端点等于换故障面。
    """
    from config import ZHIPU_OPENAI_BASE_URL
    from services import quiz_generation_service as quiz_module

    captured: dict = {}

    def fake_create(**kwargs):
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(quiz_module, "create_chat_client", fake_create)
    quiz_module._glm_verify_client.cache_clear()
    try:
        quiz_module._glm_verify_client()
    finally:
        quiz_module._glm_verify_client.cache_clear()

    assert captured["base_url"] == ZHIPU_OPENAI_BASE_URL
    assert captured["model"] == "glm-4"
    assert captured["api_key"]
