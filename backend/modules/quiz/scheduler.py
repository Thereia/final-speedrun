
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from functools import partial

import structlog

logger = structlog.get_logger()

JUDGE_DONE = "done"
JUDGE_PENDING = "pending"
JUDGE_FAILED = "failed"

JUDGE_STALE_SECONDS = 60


_inflight: set[str] = set()

_pending: set[asyncio.Task] = set()


def in_flight(history_id) -> bool:
    return str(history_id) in _inflight


def try_claim(history_id) -> bool:
    key = str(history_id)
    if key in _inflight:
        return False
    _inflight.add(key)
    return True


def release(history_id) -> None:
    _inflight.discard(str(history_id))


def schedule_judge(*, history_id, run: Callable[[], Awaitable[object]]) -> bool:
    key = str(history_id)
    if key in _inflight:
        logger.info("judge_schedule_skipped", history_id=key, reason="in_flight")
        return False
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        logger.warning("judge_schedule_no_loop", history_id=key)
        return False

    _inflight.add(key)
    task = loop.create_task(run(), name=f"quiz-judge:{key}")
    _pending.add(task)
    task.add_done_callback(partial(_on_task_done, key))
    return True


def _on_task_done(key: str, task: asyncio.Task) -> None:
    _inflight.discard(key)
    _pending.discard(task)
    if task.cancelled():
        logger.info("judge_task_cancelled", history_id=key)
        return
    exc = task.exception()
    if exc is not None:
        logger.error(
            "judge_task_crashed",
            history_id=key,
            stage="write_back",
            error=f"{type(exc).__name__}: {exc}",
        )


async def drain_judge_tasks(timeout: float = 5.0) -> None:
    tasks = [task for task in _pending if not task.done()]
    for task in tasks:
        task.cancel()
    if not tasks:
        return
    try:
        await asyncio.wait_for(
            asyncio.gather(*tasks, return_exceptions=True), timeout=timeout
        )
    except asyncio.TimeoutError:  # pragma: no cover - 任务真的不响应取消才走到
        logger.warning("judge_drain_forced", count=len(tasks), timeout=timeout)


async def wait_judge_tasks(timeout: float = 30.0) -> int:
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        tasks = [task for task in _pending if not task.done()]
        if not tasks:
            return 0
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            return len(tasks)
        await asyncio.wait(tasks, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)


def pending_tasks() -> tuple[asyncio.Task, ...]:
    return tuple(_pending)
