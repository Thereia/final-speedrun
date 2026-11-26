"""外部调用边界：一次外部调用的 deadline、错误分类、退避与异常出口。

## 只做一件事

重试**一次外部调用**（一次 SDK / HTTP 请求），不包装业务函数。业务层的重试语义
（「难度没通过就再出一道」）归业务自己——这里能做的只有「同一个请求再发一次」。

## 为什么要有它

改前每个调用点各写一套：`ChatClient` 自带 max_retries，`_verify_difficulty_by_glm`
裸调 SDK 连重试都没有，`EmbeddingService` 零重试零分类。于是同一个网关 429 在问答
链路能自愈，在出题校验和向量化上直接变成 500；而「返回少了半截」谁都不检查，
静默丢数据。

## 时间域

**`deadline_at` 的值域是 `time.monotonic()`**，绝对不能用墙钟（`time.time()`）：
NTP 回拨会让「还剩 5 分钟」突然变成一个负数，或者反过来让一个已过期的预算又
变得有效。本模块所有时间比较都在 monotonic 域内完成，不接受、也不返回墙钟时间。

## 异常出口

业务层只可能看到 `UpstreamError`（503）或 `DeadlineExceeded`（504），都是
`AppException`；SDK 的异常族（openai / 智谱 / httpx）一律在这里转掉，并用
`raise ... from exc` 保住原始栈。

## 观测

`set_listener()` 装一个回调，每次尝试发一条 `{kind, stage, attempt, duration_ms,
outcome, retried, deadline_remaining_ms}`。有了 `duration_ms`，「210s 够不够」
才不是靠猜的（docs/spec-r15-unified-model-calls.md §4 末段的回填表）。
观测点不做任何业务判断，坏了也不许影响调用本身。
"""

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

# 一次外部调用最多发几次（首次 + 两次重试）：与 ChatClient 的口径一致
MAX_ATTEMPTS = 3

# 指数退避：0.5s、1s，再加 0~0.3s 抖动。
# 抖动不是装饰：几十张卡同时撞上 429 时，没有抖动它们会在同一毫秒一起重试，
# 把限流撞成第二次限流。
BACKOFF_BASE_S = 0.5
BACKOFF_CAP_S = 8.0
BACKOFF_JITTER_S = 0.3

# 分类结果只有两种：值得再试一次，和不值得
RETRY = "retry"
FATAL = "fatal"

# 观测记录的两档粒度。
# attempt：一次「同一个请求再发一次」的尝试，预算与退避都是按它算的；
# span：一次跨了多次尝试的整段调用（流式、批量），只有调用方自己知道它从哪开始。
KIND_ATTEMPT = "attempt"
KIND_SPAN = "span"

# 观测点：默认不装。装了以后每次尝试 / 每段调用都发一条记录。
_listener: Callable[[dict[str, Any]], None] | None = None


def set_listener(fn: Callable[[dict[str, Any]], None] | None) -> None:
    """安装（或卸载）观测点；传 None 表示不要了。

    回调里不许做业务判断（不许改返回值、不许抛）——它只该把记录写进日志/指标。
    `_emit` 仍然会兜一层异常，观测点坏掉不能反过来把模型调用搞挂。
    """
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
    """发一条「整段调用」记录：只有跨多次尝试的调用方需要调它。

    单次请求的方法不用调——`call_with_policy` 每次尝试已经发过一条，两者会重复。
    流式与批量是例外：policy 只看得到「开流 + 首字」或「一批」，看不到整段，
    而「单次流 210s 够不够」「整批 embedding 120s 够不够」问的正是整段。
    """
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

# 连接层与超时类异常：与状态码无关，一律值得再试。
# 两个 SDK 各有一套同名异常且都不继承 httpx，所以只能逐个点名；
# httpx.TransportError 兜住将来直接用 httpx 的调用点。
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
    """这次失败值不值得重试：全项目只有这一处判断。

    重试：连接错误 / 超时 / 429 / 5xx
    不重试：其余 4xx（请求本身有问题，重发还是同一个错）
    认不出来的异常一律不重试——不认识的错误重试三次只会把故障时间拉长三倍，
    还顺手把真 bug 埋进日志里。
    """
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
    """把一次外部调用交给边界：预算、分类、退避、形状校验、统一异常。

    同步而不是 async：现有调用方（智谱 embedding、GLM 难度校验）的 SDK 都是同步的，
    异步入口应当 `await asyncio.to_thread(call_with_policy, ...)`——把整段重试（含
    退避 sleep）都放进线程里，事件循环一秒都不被占。

    Args:
        fn / *args / **kwargs: 真正的外部调用（例如 `client.embeddings.create`）
        deadline_at: 绝对 deadline，`time.monotonic()` 域；None 表示这次调用没有整段
            预算（单个请求的上限仍由 SDK 超时兜住）。每次调用前、每次退避前都检查
        stage: 日志与错误信息里的来源标记（embedding / glm_verify / …）
        validate: 返回形状校验，抛异常即视为「上游回了个不能用但它自己认为成功了」
            （少返条数、空 data），与空正文同级，值得再试一次

    Returns:
        fn 的返回值（形状已校验）

    Raises:
        DeadlineExceeded: 预算在调用前或退避前就没了（不会先睡再抛）
        UpstreamError: 重试次数用尽，或遇到不可重试的错误
    """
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
    """把 SDK 异常翻成业务异常，**不重试**。

    只给「没有第二次机会」的地方用：流式首字已经吐给用户之后，重放会在界面上
    出现两遍同一句话。重试语义在 `call_with_policy` 里，这里只是翻译 + 记账。
    """
    logger.error(
        "upstream_call_failed",
        stage=stage,
        attempt=attempts,
        retryable=classify(exc) == RETRY,
        error=str(exc)[:200],
    )
    raise UpstreamError(_message(stage, exc, attempts)) from exc


# ----------------------------------------------------------------------
# 内部
# ----------------------------------------------------------------------


def _record_attempt(
    *,
    stage: str,
    attempt: int,
    started_at: float,
    outcome: str,
    retried: bool,
    deadline_at: float | None,
) -> None:
    """一次尝试的记录：花了多久、成没成、还会不会再试、还剩多少预算。"""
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
    """把一条记录交给观测点；没人装、观测点坏了，都只是少一条日志。"""
    listener = _listener
    if listener is None:
        return
    try:
        listener(record)
    except Exception as exc:  # noqa: BLE001 —— 观测不许反过来打断调用
        logger.warning("model_call_listener_failed", error=str(exc)[:200])


def _remaining_ms(deadline_at: float | None) -> float | None:
    """还剩多少毫秒（没给预算就是 None），供观测记录用。"""
    remaining = _remaining(deadline_at)
    return None if remaining is None else round(remaining * 1000, 1)


def _status_code(exc: BaseException) -> int | None:
    """从各家 SDK 的异常上摸出 HTTP 状态码（三家字段位置不同）。"""
    code = getattr(exc, "status_code", None)
    if isinstance(code, int):
        return code
    code = getattr(getattr(exc, "response", None), "status_code", None)
    return code if isinstance(code, int) else None


def _message(stage: str, exc: BaseException | None, attempts: int) -> str:
    """给用户看的一句话：谁的调用、试了几次、最后是什么错。"""
    if exc is None:  # pragma: no cover - 循环至少跑一次，走不到
        return f"{stage} 调用失败（已尝试 {attempts} 次）"
    detail = (str(exc).strip().splitlines() or [""])[0]
    return f"{stage} 调用失败（已尝试 {attempts} 次）：{detail or type(exc).__name__}"


def _remaining(deadline_at: float | None) -> float | None:
    """还剩多少秒；没有预算时返回 None。"""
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
    """调之前先看还有没有时间：没时间的调用发出去也是白花钱。"""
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
    """睡一次退避；**睡完会越过 deadline 就干脆不睡**，直接抛。

    先睡再检查是错的：剩余 100ms、退避要 3s 时，用户会多等 3 秒才拿到一个「超时」。
    """
    delay = min(BACKOFF_BASE_S * (2 ** (attempt - 1)), BACKOFF_CAP_S)
    delay += random.uniform(0, BACKOFF_JITTER_S)

    remaining = _remaining(deadline_at)
    if remaining is not None and delay >= remaining:
        raise DeadlineExceeded(
            f"{stage} 调用超出时间预算（剩余 {remaining:.2f}s，退避需要 {delay:.2f}s）"
        ) from cause

    _sleep(delay)


def _sleep(seconds: float) -> None:
    """退避的实现点：单独一层是给用例换掉的（既不真等，也能断言「没睡」）。"""
    time.sleep(seconds)
