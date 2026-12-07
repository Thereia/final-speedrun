
from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

import structlog

from modules.chat.agent import events
from modules.chat.agent.failures import ERROR_CODE_CANCELLED, error_code_for
from modules.chat.agent.ports import TurnExecutor, TurnStore
from config import get_settings
from domain import RUN_STATUS_COMPLETED, RUN_STATUS_FAILED, RUN_STATUS_INTERRUPTED

logger = structlog.get_logger()

STREAM_MODES = ["custom", "values"]



@dataclass(frozen=True)
class TurnOutcome:

    answer: str
    sources: list[dict]
    stages: list[str]
    final_state: dict


PersistArgs = Callable[[TurnOutcome], dict[str, Any]]

FailArgs = Callable[[Exception, TurnOutcome], dict[str, Any] | None]

InterruptArgs = Callable[[TurnOutcome], dict[str, Any] | None]

_BACKGROUND_TASKS: set[asyncio.Task[None]] = set()


async def drain_background_writes() -> None:
    while _BACKGROUND_TASKS:
        task = next(iter(_BACKGROUND_TASKS))
        try:
            await task
        except BaseException:
            pass
        _BACKGROUND_TASKS.discard(task)

EventListener = Callable[[dict], None]


def _elapsed_ms(started_at: float, ended_at: float | None) -> int | None:
    if ended_at is None:
        return None
    return max(1, int(round((ended_at - started_at) * 1000)))


class TurnRunner:

    def __init__(
        self,
        executor: TurnExecutor,
        store: TurnStore,
        *,
        clock: Callable[[], float] | None = None,
        first_token_timeout: float | None = None,
        chunk_timeout: float | None = None,
        total_timeout: float | None = None,
    ) -> None:
        self._executor = executor
        self._store = store
        self._clock = clock or time.perf_counter
        settings = get_settings()
        self._first_token_timeout = (
            first_token_timeout
            if first_token_timeout is not None
            else settings.chat_first_token_timeout_s
        )
        self._chunk_timeout = (
            chunk_timeout if chunk_timeout is not None else settings.chat_chunk_timeout_s
        )
        self._total_timeout = (
            total_timeout if total_timeout is not None else settings.chat_total_timeout_s
        )

    async def run(
        self,
        prepared: Any,
        *,
        state_builder: Callable[[Any], dict],
        persist: PersistArgs,
        fail: FailArgs | None = None,
        interrupt: InterruptArgs | None = None,
        on_event: EventListener | None = None,
    ) -> AsyncIterator[dict]:
        state = state_builder(prepared)
        started_at = self._clock()
        state["turn_deadline_at"] = time.monotonic() + self._total_timeout

        final_state: dict = {}
        answer_parts: list[str] = []
        sources: list[dict] = []
        stage_labels: list[str] = []
        first_token_at: float | None = None
        frame_count = 0

        terminal_claimed = False
        try:
            try:
                iterator = self._executor.astream(
                    state, stream_mode=STREAM_MODES
                ).__aiter__()
                while True:
                    elapsed = self._clock() - started_at
                    if first_token_at is None:
                        wait_for = self._first_token_timeout - elapsed
                    else:
                        wait_for = self._chunk_timeout
                    remaining = self._total_timeout - elapsed
                    if remaining <= 0 or wait_for <= 0:
                        raise TimeoutError(
                            "整轮生成超时" if remaining <= 0 else "首字等待超时"
                        )
                    try:
                        mode, chunk = await asyncio.wait_for(
                            iterator.__anext__(), timeout=min(wait_for, remaining)
                        )
                    except StopAsyncIteration:
                        break
                    if mode == "custom":
                        if isinstance(chunk, dict) and "type" in chunk:
                            if chunk["type"] == "token":
                                if first_token_at is None:
                                    first_token_at = self._clock()
                                answer_parts.append(chunk.get("text", ""))
                            elif chunk["type"] == "sources":
                                sources = chunk.get("sources", [])
                            elif chunk["type"] == "stage":
                                label = chunk.get("label")
                                if label:
                                    detail = chunk.get("detail")
                                    text = f"{label} · {detail}" if detail else label
                                    if text not in stage_labels:
                                        stage_labels.append(text)
                            frame_count += 1
                            self._notify(on_event, chunk)
                            yield chunk
                    else:
                        final_state = chunk
            except Exception as exc:
                terminal_claimed = True
                await self._write_failure(
                    state["notebook_id"],
                    exc,
                    self._outcome(answer_parts, sources, stage_labels, final_state),
                    fail=fail,
                    started_at=started_at,
                    first_token_at=first_token_at,
                    finished_at=self._clock(),
                    frame_count=frame_count,
                )
                raise

            outcome = self._outcome(answer_parts, sources, stage_labels, final_state)

            terminal_claimed = True
            try:
                await self._store.write_turn(**persist(outcome))
            except asyncio.CancelledError:
                terminal_claimed = False
                raise
            except Exception as write_exc:
                await self._write_failure(
                    state["notebook_id"],
                    write_exc,
                    outcome,
                    fail=fail,
                    started_at=started_at,
                    first_token_at=first_token_at,
                    finished_at=self._clock(),
                    frame_count=frame_count,
                )
                raise

            await self._record_run(
                state["notebook_id"],
                status=RUN_STATUS_COMPLETED,
                started_at=started_at,
                first_token_at=first_token_at,
                finished_at=self._clock(),
                frame_count=frame_count + 1,
                step_count=max(1, int(outcome.final_state.get("tool_rounds", 0)) + 1),
            )

            frame = events.done(
                notebook_id=state["notebook_id"],
                knowledge_points=final_state.get("knowledge_points", []),
                selected_tools=final_state.get("selected_tools", []),
                invalid_citations=final_state.get("invalid_citations", []),
            )
            self._notify(on_event, frame)
            yield frame
        finally:
            if not terminal_claimed:
                self._schedule_interrupt(
                    state["notebook_id"],
                    self._outcome(answer_parts, sources, stage_labels, final_state),
                    interrupt=interrupt,
                    started_at=started_at,
                    first_token_at=first_token_at,
                    finished_at=self._clock(),
                    frame_count=frame_count,
                )

    def _schedule_interrupt(
        self,
        notebook_id: str,
        outcome: TurnOutcome,
        *,
        interrupt: InterruptArgs | None,
        started_at: float,
        first_token_at: float | None,
        finished_at: float,
        frame_count: int,
    ) -> None:
        task = asyncio.create_task(
            self._write_interrupted(
                notebook_id,
                outcome,
                interrupt=interrupt,
                started_at=started_at,
                first_token_at=first_token_at,
                finished_at=finished_at,
                frame_count=frame_count,
            )
        )
        _BACKGROUND_TASKS.add(task)
        task.add_done_callback(_BACKGROUND_TASKS.discard)

    async def _write_interrupted(
        self,
        notebook_id: str,
        outcome: TurnOutcome,
        *,
        interrupt: InterruptArgs | None,
        started_at: float,
        first_token_at: float | None,
        finished_at: float,
        frame_count: int,
    ) -> None:
        try:
            if interrupt is not None:
                try:
                    args = interrupt(outcome)
                except Exception as e:
                    logger.error(
                        "interrupt_args_failed",
                        notebook_id=notebook_id,
                        error=str(e),
                    )
                    args = None
                if args is not None:
                    try:
                        await self._store.write_turn(**args)
                    except Exception as e:
                        logger.error(
                            "interrupted_turn_write_failed",
                            notebook_id=notebook_id,
                            error=str(e),
                        )
            await self._record_run(
                notebook_id,
                status=RUN_STATUS_INTERRUPTED,
                error_code=ERROR_CODE_CANCELLED,
                started_at=started_at,
                first_token_at=first_token_at,
                finished_at=finished_at,
                frame_count=frame_count,
            )
        except Exception as e:
            logger.error(
                "interrupted_turn_failed",
                notebook_id=notebook_id,
                error=str(e),
            )

    @staticmethod
    def _outcome(
        answer_parts: list[str],
        sources: list[dict],
        stage_labels: list[str],
        final_state: dict,
    ) -> TurnOutcome:
        """把循环里累积的东西装成一份产物（成功与失败共用同一口径）。"""
        return TurnOutcome(
            answer="".join(answer_parts) or final_state.get("final_response", ""),
            sources=sources,
            stages=stage_labels,
            final_state=final_state,
        )

    async def _write_failure(
        self,
        notebook_id: str,
        exc: Exception,
        outcome: TurnOutcome,
        *,
        fail: FailArgs | None,
        started_at: float,
        first_token_at: float | None,
        finished_at: float,
        frame_count: int,
    ) -> None:
        code = error_code_for(exc)
        if fail is not None:
            try:
                args = fail(exc, outcome)
            except Exception as e:
                logger.error(
                    "failure_args_failed",
                    notebook_id=notebook_id,
                    error_code=code,
                    error=str(e),
                )
                args = None
            if args is not None:
                try:
                    await self._store.write_turn(**args)
                except Exception as e:
                    logger.error(
                        "failed_turn_write_failed",
                        notebook_id=notebook_id,
                        error_code=code,
                        error=str(e),
                    )
        await self._record_run(
            notebook_id,
            status=RUN_STATUS_FAILED,
            error_code=code,
            started_at=started_at,
            first_token_at=first_token_at,
            finished_at=finished_at,
            frame_count=frame_count,
            step_count=max(1, int(outcome.final_state.get("tool_rounds", 0)) + 1),
        )

    async def _record_run(
        self,
        notebook_id: str,
        *,
        status: str,
        error_code: str | None = None,
        started_at: float,
        first_token_at: float | None,
        finished_at: float,
        frame_count: int,
        step_count: int = 1,
    ) -> None:
        try:
            await self._store.write_run(
                notebook_id=notebook_id,
                status=status,
                error_code=error_code,
                attempt_no=1,
                step_count=step_count,
                first_token_ms=_elapsed_ms(started_at, first_token_at),
                total_ms=_elapsed_ms(started_at, finished_at),
                frame_count=frame_count,
            )
        except Exception as e:
            logger.error(
                "generation_run_write_failed",
                notebook_id=notebook_id,
                status=status,
                error=str(e),
            )

    @staticmethod
    def _notify(on_event: EventListener | None, frame: dict) -> None:
        """把帧递给观测点。没有观测点就什么都不做（默认路径零开销、零改变）。"""
        if on_event is not None:
            on_event(frame)
