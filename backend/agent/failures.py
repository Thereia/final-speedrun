
from __future__ import annotations

from exceptions import DeadlineExceeded, UpstreamError

ERROR_CODE_UPSTREAM = "upstream_error"
ERROR_CODE_UPSTREAM_TIMEOUT = "upstream_timeout"
ERROR_CODE_INTERNAL = "internal"
ERROR_CODE_CANCELLED = "cancelled"

_UPSTREAM_MODULES = frozenset(
    {"openai", "httpx", "httpcore", "langchain_openai", "anthropic", "zhipuai"}
)

FAILURE_MESSAGE_MAX_CHARS = 200

_FAILURE_REASON_MAX_CHARS = 60

_PAYLOAD_MARKERS = (
    "{",
    "}",
    "[",
    "]",
    "<",
    ">",
    '"',
    "'",
    "\\",
    "\n",
    "\r",
    "\t",
    "http://",
    "https://",
)

_GENERIC_REASONS = {
    ERROR_CODE_UPSTREAM: "上游服务返回错误",
    ERROR_CODE_UPSTREAM_TIMEOUT: "上游响应超时",
    ERROR_CODE_INTERNAL: "处理时出现内部错误",
}


def error_code_for(exc: BaseException) -> str:
    for candidate in _exception_chain(exc):
        code = _classify_single(candidate)
        if code is not None:
            return code
    return ERROR_CODE_INTERNAL


def _exception_chain(exc: BaseException, depth: int = 3) -> list[BaseException]:
    chain: list[BaseException] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen and len(chain) < depth:
        chain.append(current)
        seen.add(id(current))
        current = current.__cause__
    return chain


def _classify_single(exc: BaseException) -> str | None:
    if isinstance(exc, DeadlineExceeded):
        return ERROR_CODE_UPSTREAM_TIMEOUT
    if isinstance(exc, UpstreamError):
        return ERROR_CODE_UPSTREAM
    if isinstance(exc, TimeoutError):
        return ERROR_CODE_UPSTREAM_TIMEOUT
    module = type(exc).__module__.split(".", 1)[0]
    if module in _UPSTREAM_MODULES:
        if "timeout" in type(exc).__name__.lower():
            return ERROR_CODE_UPSTREAM_TIMEOUT
        return ERROR_CODE_UPSTREAM
    return None


def failure_message(exc: BaseException) -> str:
    code = error_code_for(exc)
    reason = _short_reason(exc) if code == ERROR_CODE_INTERNAL else None
    text = f"生成失败：{reason or _GENERIC_REASONS[code]}，请稍后重试"
    return text[:FAILURE_MESSAGE_MAX_CHARS]


def _short_reason(exc: BaseException) -> str | None:
    text = str(exc).strip()
    if not text:
        return None
    first_line = text.splitlines()[0].strip()
    if not first_line or len(first_line) > _FAILURE_REASON_MAX_CHARS:
        return None
    if any(marker in first_line for marker in _PAYLOAD_MARKERS):
        return None
    return first_line
