
import httpx
import pytest

from modules.chat.agent.failures import (
    ERROR_CODE_INTERNAL,
    ERROR_CODE_UPSTREAM,
    ERROR_CODE_UPSTREAM_TIMEOUT,
    error_code_for,
    failure_message,
)

pytestmark = pytest.mark.unit


def test_error_code_for_sorts_exceptions_into_three_codes():
    assert error_code_for(TimeoutError("read timed out")) == ERROR_CODE_UPSTREAM_TIMEOUT
    assert error_code_for(httpx.ReadTimeout("slow")) == ERROR_CODE_UPSTREAM_TIMEOUT
    assert error_code_for(httpx.ConnectError("boom")) == ERROR_CODE_UPSTREAM
    assert error_code_for(RuntimeError("provider 挂了")) == ERROR_CODE_INTERNAL


def test_failure_message_never_replays_the_upstream_payload():
    payload = '{"error":"invalid api key","trace":"0123456789abcdef"}'

    text = failure_message(httpx.ConnectError(payload))

    assert text.startswith("生成失败：")
    assert len(text) <= 200
    assert payload not in text
    assert "invalid api key" not in text
    assert "0123456789abcdef" not in text


def test_failure_message_keeps_a_short_internal_reason():
    text = failure_message(RuntimeError("provider 挂了"))

    assert text == "生成失败：provider 挂了，请稍后重试"


def test_failure_message_stays_bounded_for_absurd_exceptions():
    text = failure_message(RuntimeError("x" * 500))

    assert len(text) <= 200
    assert "生成失败：" in text
    assert "处理时出现内部错误" in text


def test_failure_message_for_timeout_is_generic():
    text = failure_message(TimeoutError("_ssl.c: 连不上 127.0.0.1:7890"))

    assert text == "生成失败：上游响应超时，请稍后重试"


def test_upstream_error_is_an_upstream_error_even_when_caused_by_shape():
    from exceptions import UpstreamError

    try:
        try:
            raise ValueError("上游返回的 choices 为空")
        except Exception as shape:
            raise UpstreamError("chat 调用失败（已尝试 3 次）：choices 为空") from shape
    except UpstreamError as wrapped:
        assert error_code_for(wrapped) == ERROR_CODE_UPSTREAM
        assert failure_message(wrapped) == "生成失败：上游服务返回错误，请稍后重试"


def test_deadline_exceeded_is_a_timeout_not_an_internal_error():
    from exceptions import DeadlineExceeded

    bare = DeadlineExceeded("chat_stream 调用超出时间预算（已尝试 0 次，剩余 -0.30s）")
    assert error_code_for(bare) == ERROR_CODE_UPSTREAM_TIMEOUT
    assert failure_message(bare) == "生成失败：上游响应超时，请稍后重试"

    try:
        try:
            raise httpx.ConnectError("boom")
        except Exception as upstream:
            raise DeadlineExceeded("chat_stream 调用超出时间预算") from upstream
    except DeadlineExceeded as wrapped:
        assert error_code_for(wrapped) == ERROR_CODE_UPSTREAM_TIMEOUT

def test_error_code_follows_explicit_cause():
    import httpx

    try:
        try:
            raise httpx.ConnectError("boom")
        except Exception as upstream:
            raise RuntimeError("wrapped") from upstream
    except RuntimeError as wrapped:
        assert error_code_for(wrapped) == ERROR_CODE_UPSTREAM


def test_error_code_ignores_implicit_context():
    import httpx

    try:
        try:
            raise httpx.ConnectError("boom")
        except Exception:
            raise RuntimeError("our bug")
    except RuntimeError as wrapped:
        assert error_code_for(wrapped) == ERROR_CODE_INTERNAL
