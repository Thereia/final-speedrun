
from __future__ import annotations

import random
import time
from typing import Any, Callable, NoReturn, TypeVar

import httpx
import structlog
from openai import APIConnectionError as _OpenAIConnectionError
from openai import APITimeoutError as _OpenAITimeoutError
from zhipuai import APIConnectionError as _ZhipuConnectionError
from zhipuai import APITimeoutError as _ZhipuTimeoutError

from exceptions import DeadlineExceeded, UpstreamError

logger = structlog.get_logger()

T = TypeVar("T")

MAX_ATTEMPTS = 3

BACKOFF_BASE_S = 0.5
BACKOFF_CAP_S = 8.0
BACKOFF_JITTER_S = 0.3

RETRY = "retry"
FATAL = "fatal"

KIND_ATTEMPT = "attempt"
KIND_SPAN = "span"

_listener: Callable[[dict[str, Any]], None] | None = None


def set_listener(fn: Callable[[dict[str, Any]], None] | None) -> None:
    global _listener
    _listener = fn


def observe_span(
    *,
    stage: str,
    started_at: float,
    outcome: str,
    attempts: int = 1,
    deadline_at: float | None = None,
) -> None:
    _emit(
        {
            "kind": KIND_SPAN,
            "stage": stage,
            "attempt": attempts,
            "duration_ms": round((time.monotonic() - started_at) * 1000, 1),
            "outcome": outcome,
            "retried": attempts > 1,
            "deadline_remaining_ms": _remaining_ms(deadline_at),
        }
    )

_TRANSIENT_ERRORS = (
    _OpenAIConnectionError,
    _OpenAITimeoutError,
    _ZhipuConnectionError,
    _ZhipuTimeoutError,
    httpx.TransportError,
    ConnectionError,
    TimeoutError,
)


def classify(exc: BaseException) -> str:
    code = _status_code(exc)
    if code is not None:
        return RETRY if code == 429 or code >= 500 else FATAL
    if isinstance(exc, _TRANSIENT_ERRORS):
        return RETRY
    return FATAL


def call_with_policy(
    fn: Callable[..., T],
    *args: Any,
    deadline_at: float | None,
    stage: str,
    validate: Callable[[T], None] | None = None,
    **kwargs: Any,
) -> T:
    last_exc: BaseException | None = None

    for attempt in range(1, MAX_ATTEMPTS + 1):
        _require_time_left(deadline_at, stage=stage, attempt=attempt, cause=last_exc)

        started_at = time.monotonic()
        try:
            result = fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 —— 要不要重试由 classify() 说了算
            last_exc = exc
            if classify(exc) == FATAL:
                _record_attempt(
                    stage=stage,
                    attempt=attempt,
                    started_at=started_at,
                    outcome="fatal",
                    retried=False,
                    deadline_at=deadline_at,
                )
                logger.error(
                    "upstream_call_failed",
                    stage=stage,
                    attempt=attempt,
                    retryable=False,
                    error=str(exc)[:200],
                )
                raise UpstreamError(_message(stage, exc, attempt)) from exc
            _record_attempt(
                stage=stage,
                attempt=attempt,
                started_at=started_at,
                outcome="error",
                retried=attempt < MAX_ATTEMPTS,
                deadline_at=deadline_at,
            )
        else:
            try:
                if validate is not None:
                    validate(result)
            except Exception as exc:  # noqa: BLE001 —— 形状不对 = 上游回了半截
                last_exc = exc
                _record_attempt(
                    stage=stage,
                    attempt=attempt,
                    started_at=started_at,
                    outcome="invalid",
                    retried=attempt < MAX_ATTEMPTS,
                    deadline_at=deadline_at,
                )
            else:
                _record_attempt(
                    stage=stage,
                    attempt=attempt,
                    started_at=started_at,
                    outcome="ok",
                    retried=False,
                    deadline_at=deadline_at,
                )
                return result

        logger.warning(
            "upstream_call_retry",
            stage=stage,
            attempt=attempt,
            error=str(last_exc)[:200],
        )
        if attempt < MAX_ATTEMPTS:
            _backoff(attempt, deadline_at=deadline_at, stage=stage, cause=last_exc)

    raise UpstreamError(_message(stage, last_exc, MAX_ATTEMPTS)) from last_exc


def translate(exc: BaseException, *, stage: str, attempts: int = 1) -> NoReturn:
    logger.error(
        "upstream_call_failed",
        stage=stage,
        attempt=attempts,
        retryable=classify(exc) == RETRY,
        error=str(exc)[:200],
    )
    raise UpstreamError(_message(stage, exc, attempts)) from exc




def _record_attempt(
    *,
    stage: str,
    attempt: int,
    started_at: float,
    outcome: str,
    retried: bool,
    deadline_at: float | None,
) -> None:
    _emit(
        {
            "kind": KIND_ATTEMPT,
            "stage": stage,
            "attempt": attempt,
            "duration_ms": round((time.monotonic() - started_at) * 1000, 1),
            "outcome": outcome,
            "retried": retried,
            "deadline_remaining_ms": _remaining_ms(deadline_at),
        }
    )


def _emit(record: dict[str, Any]) -> None:
    listener = _listener
    if listener is None:
        return
    try:
        listener(record)
    except Exception as exc:  # noqa: BLE001 —— 观测不许反过来打断调用
        logger.warning("model_call_listener_failed", error=str(exc)[:200])


def _remaining_ms(deadline_at: float | None) -> float | None:
    remaining = _remaining(deadline_at)
    return None if remaining is None else round(remaining * 1000, 1)


def _status_code(exc: BaseException) -> int | None:
    code = getattr(exc, "status_code", None)
    if isinstance(code, int):
        return code
    code = getattr(getattr(exc, "response", None), "status_code", None)
    return code if isinstance(code, int) else None


def _message(stage: str, exc: BaseException | None, attempts: int) -> str:
    if exc is None:  # pragma: no cover - 循环至少跑一次，走不到
        return f"{stage} 调用失败（已尝试 {attempts} 次）"
    detail = (str(exc).strip().splitlines() or [""])[0]
    return f"{stage} 调用失败（已尝试 {attempts} 次）：{detail or type(exc).__name__}"


def _remaining(deadline_at: float | None) -> float | None:
    if deadline_at is None:
        return None
    return deadline_at - time.monotonic()


def _require_time_left(
    deadline_at: float | None,
    *,
    stage: str,
    attempt: int,
    cause: BaseException | None,
) -> None:
    remaining = _remaining(deadline_at)
    if remaining is not None and remaining <= 0:
        raise DeadlineExceeded(
            f"{stage} 调用超出时间预算（已尝试 {attempt - 1} 次，剩余 {remaining:.2f}s）"
        ) from cause


def _backoff(
    attempt: int,
    *,
    deadline_at: float | None,
    stage: str,
    cause: BaseException | None,
) -> None:
    delay = min(BACKOFF_BASE_S * (2 ** (attempt - 1)), BACKOFF_CAP_S)
    delay += random.uniform(0, BACKOFF_JITTER_S)

    remaining = _remaining(deadline_at)
    if remaining is not None and delay >= remaining:
        raise DeadlineExceeded(
            f"{stage} 调用超出时间预算（剩余 {remaining:.2f}s，退避需要 {delay:.2f}s）"
        ) from cause

    _sleep(delay)


def _sleep(seconds: float) -> None:
    time.sleep(seconds)
