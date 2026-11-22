"""失败分类与用户文案（ADR-002 切片三 B1：失败轮留痕）。

失败要同时喂给三个读者：消息行的 status / error_code、运行记录的 error_code、
SSE error 帧的 code。三处若各自判异常类型，就会出现「前端拿 upstream_timeout、
库里记 internal」这种自相矛盾，所以分类只允许一处定义（agent/failures.py）。

文案的口径来自 agent-plan-v1 §5-2：content 是 ≤200 字中文文案，上游原文只进日志。
网关的 5xx 报文经常是整段 JSON（含 key、trace），照抄给用户既是噪音也是泄漏。
"""

import httpx
import pytest

from agent.failures import (
    ERROR_CODE_INTERNAL,
    ERROR_CODE_UPSTREAM,
    ERROR_CODE_UPSTREAM_TIMEOUT,
    error_code_for,
    failure_message,
)

pytestmark = pytest.mark.unit


def test_error_code_for_sorts_exceptions_into_three_codes():
    """超时 / 上游 / 内部三分：前端只认这三个 code，分错了就没法提示怎么重试。"""
    # asyncio.timeout 抛的就是内建 TimeoutError（py3.11+ 同一类型）
    assert error_code_for(TimeoutError("read timed out")) == ERROR_CODE_UPSTREAM_TIMEOUT
    # SDK 自己的超时类型（httpx / openai）不是内建 TimeoutError，靠类名兜住
    assert error_code_for(httpx.ReadTimeout("slow")) == ERROR_CODE_UPSTREAM_TIMEOUT
    assert error_code_for(httpx.ConnectError("boom")) == ERROR_CODE_UPSTREAM
    # 节点、仓储、代码 bug 引起的异常都是内部错误
    assert error_code_for(RuntimeError("provider 挂了")) == ERROR_CODE_INTERNAL


def test_failure_message_never_replays_the_upstream_payload():
    """上游原文（整段 JSON / key / trace）不许出现在用户看到的失败说明里。"""
    payload = '{"error":"invalid api key","trace":"0123456789abcdef"}'

    text = failure_message(httpx.ConnectError(payload))

    assert text.startswith("生成失败：")
    assert len(text) <= 200
    assert payload not in text
    assert "invalid api key" not in text
    assert "0123456789abcdef" not in text


def test_failure_message_keeps_a_short_internal_reason():
    """内部错误可以带一句短原因（不是上游报文），便于用户描述问题。"""
    text = failure_message(RuntimeError("provider 挂了"))

    assert text == "生成失败：provider 挂了，请稍后重试"


def test_failure_message_stays_bounded_for_absurd_exceptions():
    """超长异常文本不许撑爆 200 字上限：取不到安全短原因就回落通用文案。"""
    text = failure_message(RuntimeError("x" * 500))

    assert len(text) <= 200
    assert "生成失败：" in text
    assert "处理时出现内部错误" in text


def test_failure_message_for_timeout_is_generic():
    """超时是上游问题：文案固定，不透传底层 socket 之类的细节。"""
    text = failure_message(TimeoutError("_ssl.c: 连不上 127.0.0.1:7890"))

    assert text == "生成失败：上游响应超时，请稍后重试"

def test_error_code_follows_explicit_cause():
    """显式 from 链：节点把上游异常包一层，仍按上游分类。"""
    import httpx

    try:
        try:
            raise httpx.ConnectError("boom")
        except Exception as upstream:
            raise RuntimeError("wrapped") from upstream
    except RuntimeError as wrapped:
        assert error_code_for(wrapped) == ERROR_CODE_UPSTREAM


def test_error_code_ignores_implicit_context():
    """隐式 context：在 except 里新抛的内部错误不能被记成上游错误。"""
    import httpx

    try:
        try:
            raise httpx.ConnectError("boom")
        except Exception:
            raise RuntimeError("our bug")
    except RuntimeError as wrapped:
        assert error_code_for(wrapped) == ERROR_CODE_INTERNAL
