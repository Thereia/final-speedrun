
from __future__ import annotations

import asyncio
import contextlib
import os
import socket
import sys
import time
import uuid
from pathlib import Path

import structlog

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from domain import (
    QUIZ_SET_FAILED,
    QUIZ_SET_INTERRUPTED,
    QUIZ_SET_RUNNING,
)
from modules.quiz.generation import quiz_generation_service
from modules.quiz.set_service import DEFAULT_QUIZ_TYPES, LeaseLost, quiz_set_service
from storage.database import get_session
from modules.quiz.set_repository import QuizSetRepository

logger = structlog.get_logger()

LEASE_SECONDS = 60

HEARTBEAT_SECONDS = LEASE_SECONDS // 4
RECONCILE_SECONDS = LEASE_SECONDS // 2

AUTO_RETRY_LIMIT = 1

QUIZ_WORKER_MAX_CONCURRENCY = 1

SHUTDOWN_DRAIN_SECONDS = 10

CANCELLED_ERROR_MESSAGE = "服务关停，生成已中断"

LEASE_RECLAIM_LIMIT = 3

_ERROR_MESSAGE_LIMIT = 200

_SOURCES_BUDGET_S = 300.0


def _brief(error: object) -> str:
    text = str(error).replace("\n", " ").strip()
    return text[:_ERROR_MESSAGE_LIMIT]


def _new_owner() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


class QuizGenerationWorker:

    def __init__(
        self,
        session_factory=get_session,
        sets=None,
        generation=None,
        poll_interval: float = 5,
        lease_seconds: int = LEASE_SECONDS,
        max_concurrency: int = QUIZ_WORKER_MAX_CONCURRENCY,
        repository: QuizSetRepository | None = None,
    ) -> None:
        self._session = session_factory
        self._sets = sets or quiz_set_service
        self._repository = repository or QuizSetRepository()
        self._generation = generation or quiz_generation_service
        self.poll_interval = poll_interval
        self.lease_seconds = lease_seconds
        self.max_concurrency = max_concurrency
        self.running = False
        self._owner = _new_owner()
        self._jobs: set[asyncio.Task] = set()
        self._leased: dict[str, tuple[int, asyncio.Task | None]] = {}
        self._finishing: set[asyncio.Task] = set()
        self.heartbeat_seconds = max(lease_seconds / 4, 0.05)
        self.reconcile_seconds = max(lease_seconds / 2, 0.05)
        self._cap_blocked_rounds = 0


    async def process_quiz_set(self, set_id: str) -> None:
        from exceptions import NotFoundException

        try:
            claim = await self._sets.claim(
                set_id,
                owner=self._owner,
                lease_seconds=self.lease_seconds,
                auto_retry_limit=AUTO_RETRY_LIMIT,
            )
        except NotFoundException:
            claim = None
        if claim is None:
            logger.info("quiz_set_not_claimable", set_id=str(set_id))
            return

        logger.info(
            "quiz_set_claimed",
            set_id=str(set_id),
            lease_token=claim["lease_token"],
        )
        await self._pipeline(claim)

    async def _pipeline(self, claim: dict) -> None:
        set_id = claim["id"]
        task = asyncio.current_task()
        self._leased[set_id] = (claim["lease_token"], task)
        try:
            await self._run_pipeline(set_id, claim["lease_token"])
            again = await self._claim_auto_retry(set_id)
            if again is not None:
                self._leased[set_id] = (again["lease_token"], task)
                await self._run_pipeline(set_id, again["lease_token"])
        finally:
            self._leased.pop(set_id, None)

    async def _claim_auto_retry(self, set_id: str) -> dict | None:
        snapshot = await self._snapshot(set_id)
        if snapshot is None or snapshot["status"] != QUIZ_SET_FAILED:
            return None
        if (snapshot["auto_retries_used"] or 0) >= AUTO_RETRY_LIMIT:
            return None

        claim = await self._sets.claim(
            set_id,
            owner=self._owner,
            lease_seconds=self.lease_seconds,
            auto_retry_limit=AUTO_RETRY_LIMIT,
        )
        if claim is None:
            return None
        logger.info(
            "quiz_set_auto_retry",
            set_id=str(set_id),
            attempt=(snapshot["auto_retries_used"] or 0) + 1,
            missing=len(await self._sets.free_slots(set_id)),
            last_error=snapshot["error_message"],
        )
        return claim

    async def _run_pipeline(self, set_id: str, token: int) -> None:
        requested = 1
        generated = 0
        failed = 0
        note = None
        last_error = None
        stage = "start"
        try:
            snapshot = await self._snapshot(set_id)
            if snapshot is None:
                return

            requested = int(snapshot["requested_count"] or 0)
            failed = 0
            last_error = snapshot["error_message"]

            slots = await self._sets.free_slots(set_id)
            free = len(slots)
            generated = max(requested - free, 0)

            logger.info(
                "quiz_set_pipeline_started",
                set_id=str(set_id),
                requested=requested,
                filled=generated,
                free=free,
            )

            prepared = await self._prepare_sources(set_id, snapshot, free)
            sources = prepared["sources"] if prepared else None
            note = prepared["note"] if prepared else None
            if sources is not None and len(sources) < free:
                last_error = (
                    f"课件里只提炼出 {len(sources)} 个可出题的知识点，"
                    f"本次只出 {len(sources)} 道"
                )
                slots = slots[: len(sources)]

            logger.info(
                "quiz_slots_selected",
                set_id=str(set_id),
                requested=requested,
                free=free,
                capped=len(slots) < free,
            )

            asked: list[str] = await self._asked_questions(set_id) if sources else []

            allowed = list(snapshot.get("quiz_types") or DEFAULT_QUIZ_TYPES)
            for index, slot in enumerate(slots):
                source = sources[index] if sources else None
                quiz_type = allowed[slot % len(allowed)]
                try:
                    quiz = await self._generation.generate_quiz_with_verification(
                        set_id=set_id,
                        quiz_type=quiz_type,
                        session_id=f"quiz-{set_id}",
                        knowledge_point=source["knowledge_point"] if source else None,
                        evidence=source["evidence"] if source else None,
                        avoid_questions=asked,
                        slot=slot,
                        lease_token=token,
                    )
                except LeaseLost:
                    raise
                except Exception as exc:  # noqa: BLE001 —— 单题失败不该中止整批
                    failed += 1
                    last_error = (
                        f"第 {generated + failed}/{requested} 道题生成失败："
                        f"{_brief(exc)}"
                    )
                    stage = "failed_count_write"
                    await self._sets.update_fields(
                        set_id,
                        lease_token=token,
                        failed_count=failed,
                        error_message=last_error,
                    )
                    logger.error(
                        "quiz_set_quiz_failed",
                        set_id=str(set_id),
                        slot=slot,
                        attempted=generated + failed,
                        requested=requested,
                        error=str(exc),
                    )
                    continue

                if quiz is None:
                    logger.warning(
                        "quiz_slot_skip_counted_full",
                        set_id=str(set_id),
                        slot=slot,
                    )
                    continue

                generated += 1
                question = quiz.get("question")
                if question:
                    asked.append(question)
                logger.info(
                    "quiz_set_quiz_generated",
                    set_id=str(set_id),
                    slot=slot,
                    generated=generated,
                    requested=requested,
                )

            stage = "finish"
            finished = await self._sets.finish(
                set_id,
                error_message=(
                    note
                    if generated >= requested
                    else f"{note}；{last_error}" if note else last_error
                ),
                lease_token=token,
            )
            if not finished:
                logger.warning(
                    "quiz_set_finish_rejected",
                    set_id=str(set_id),
                    lease_token=token,
                    generated=generated,
                    requested=requested,
                )
        except asyncio.CancelledError:
            await self._finish_cancelled(set_id, token)
            logger.warning(
                "quiz_set_cancelled",
                set_id=str(set_id),
                generated=generated,
                requested=requested,
            )
            raise
        except LeaseLost:
            logger.warning(
                "quiz_set_lease_lost_spend",
                set_id=str(set_id),
                lease_token=token,
                generated_this_claim=generated,
                requested=requested,
                stage=stage,
            )
        except Exception as exc:  # noqa: BLE001 —— 收尾异常也要给套卡一个终态
            logger.error(
                "quiz_set_pipeline_crashed", set_id=str(set_id), error=str(exc)
            )
            await self._fail_quietly(set_id, token, exc)

    async def _prepare_sources(
        self, set_id: str, snapshot: dict, missing: int
    ) -> dict | None:
        file_ids = snapshot.get("source_file_ids") or []
        if snapshot.get("source") != "material" or not file_ids:
            return None

        prepare = getattr(self._generation, "prepare_quiz_sources", None)
        if prepare is None:
            logger.warning("quiz_sources_unavailable", set_id=str(set_id))
            return None

        return await prepare(
            set_id=set_id,
            notebook_id=snapshot["notebook_id"],
            user_id=snapshot["user_id"],
            file_ids=list(file_ids),
            count=missing,
            topic=snapshot.get("topic"),
            deadline_at=time.monotonic() + _SOURCES_BUDGET_S,
        )

    async def _asked_questions(self, set_id: str) -> list[str]:
        async with self._session() as session:
            return await self._repository.questions(
                session, uuid.UUID(str(set_id))
            )

    async def _fail_quietly(self, set_id: str, token: int, error: object) -> None:
        try:
            written = await self._sets.finish(
                set_id, error_message=_brief(error), lease_token=token
            )
            if not written:
                logger.warning(
                    "quiz_set_fail_rejected",
                    set_id=str(set_id),
                    lease_token=token,
                )
        except Exception as exc:  # noqa: BLE001
            logger.error("quiz_set_fail_quietly_error", set_id=str(set_id), error=str(exc))

    async def _finish_cancelled(self, set_id: str, token: int) -> None:
        task = asyncio.ensure_future(self._write_cancelled_status(set_id, token))
        self._finishing.add(task)
        task.add_done_callback(self._finishing.discard)
        with contextlib.suppress(Exception):
            await asyncio.shield(task)

    async def _write_cancelled_status(self, set_id: str, token: int) -> None:
        try:
            written = await self._sets.finish(
                set_id, error_message=CANCELLED_ERROR_MESSAGE, lease_token=token
            )
        except LeaseLost:
            logger.warning(
                "quiz_set_cancelled_lease_lost", set_id=str(set_id), lease_token=token
            )
            return
        except Exception as exc:  # noqa: BLE001 —— 关停路径不能把进程带走
            logger.error(
                "quiz_set_cancelled_write_failed", set_id=str(set_id), error=str(exc)
            )
            return
        if not written:
            logger.warning(
                "quiz_set_cancelled_rejected", set_id=str(set_id), lease_token=token
            )

    async def _snapshot(self, set_id: str) -> dict | None:
        from exceptions import NotFoundException

        try:
            return await self._sets.snapshot(set_id)
        except NotFoundException:
            return None


    def _track(self, task: asyncio.Task, set_id: str) -> None:
        self._jobs.add(task)

        def _done(finished: asyncio.Task) -> None:
            self._jobs.discard(finished)
            if not finished.cancelled() and finished.exception() is not None:
                logger.error(
                    "quiz_set_generation_crashed",
                    set_id=set_id,
                    error=str(finished.exception()),
                )

        task.add_done_callback(_done)

    def schedule(self, set_id: str) -> None:
        try:
            task = asyncio.create_task(process_quiz_set(set_id))
        except RuntimeError:
            logger.warning("quiz_set_generation_not_scheduled", set_id=set_id)
            return
        self._track(task, set_id)


    async def _heartbeat_loop(self) -> None:
        while self.running:
            expected = time.monotonic() + self.heartbeat_seconds
            await asyncio.sleep(self.heartbeat_seconds)
            late = time.monotonic() - expected
            if late > self.heartbeat_seconds:
                logger.warning(
                    "heartbeat_lag_ms",
                    lag_ms=int(late * 1000),
                    leased=len(self._leased),
                )
            if not self._leased:
                continue
            try:
                await self._heartbeat_once()
            except Exception as exc:  # noqa: BLE001 —— 心跳循环不能因一次抖动退出
                logger.error("quiz_worker_heartbeat_error", error=str(exc))
                continue

    async def _heartbeat_once(self) -> None:
        leased_ids = set(self._leased)
        renewed = await self._sets.renew_leases(
            owner=self._owner,
            set_ids=list(leased_ids),
            lease_seconds=self.lease_seconds,
        )
        lost = leased_ids - set(renewed)
        if not lost:
            return

        rows = await self._sets.lease_states(list(lost))
        for set_id, status in rows.items():
            token, task = self._leased.pop(set_id, (None, None))
            if status != QUIZ_SET_RUNNING:
                logger.debug("quiz_set_lease_released", set_id=set_id, status=status)
                continue
            logger.warning(
                "quiz_set_lease_lost",
                set_id=set_id,
                owner=self._owner,
                lease_token=token,
            )
            if task is not None and not task.done():
                task.cancel()
        for set_id in set(lost) - set(rows):
            self._leased.pop(set_id, None)


    async def start(self) -> None:
        self.running = True
        logger.info(
            "quiz_worker_started",
            poll_interval=self.poll_interval,
            poll_interval_policy="派发周期",
            lease_seconds=self.lease_seconds,
            heartbeat_seconds=self.heartbeat_seconds,
            reconcile_seconds=self.reconcile_seconds,
            owner=self._owner,
        )
        heartbeat = asyncio.create_task(self._heartbeat_loop())

        try:
            try:
                await self.reconcile_once()
            except Exception as exc:  # noqa: BLE001 —— 第一轮失败不该带走 worker
                logger.error("quiz_worker_poll_error", error=str(exc))
            last = time.monotonic()
            while self.running:
                now = time.monotonic()
                try:
                    if now - last >= self.reconcile_seconds:
                        await self.reconcile_once()
                        last = now
                    await self._dispatch_once()
                except Exception as exc:  # noqa: BLE001 —— 一轮出错不能停下循环
                    logger.error("quiz_worker_poll_error", error=str(exc))
                await asyncio.sleep(self.poll_interval)
        except KeyboardInterrupt:
            logger.info("quiz_worker_interrupted")
        finally:
            self.running = False
            heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat
            logger.info("quiz_worker_stopped")


    async def reconcile_once(self) -> int:
        started = time.monotonic()
        finished = await self._sets.finish_satisfied()
        reclaimed = await self._sets.reclaim_expired(
            lease_seconds=self.lease_seconds, limit=LEASE_RECLAIM_LIMIT
        )
        dispatched = await self._dispatch_once()
        own_running = await self._sets.running_count(self._owner)
        interrupted = sum(
            1 for row in reclaimed if row["status"] == QUIZ_SET_INTERRUPTED
        )

        logger.info(
            "quiz_worker_reconcile",
            finished=len(finished),
            reclaimed=len(reclaimed),
            interrupted=interrupted,
            dispatched=dispatched,
            running=own_running,
            cap=self.max_concurrency,
            took_ms=int((time.monotonic() - started) * 1000),
        )

        if own_running >= self.max_concurrency:
            self._cap_blocked_rounds += 1
            if self._cap_blocked_rounds == 3:
                logger.warning(
                    "quiz_worker_cap_starved",
                    cap=self.max_concurrency,
                    running=own_running,
                    leased=list(self._leased),
                )
        else:
            self._cap_blocked_rounds = 0

        return len(finished) + len(reclaimed)

    async def _dispatch_once(self) -> int:
        dispatched = 0
        while (
            self.running
            and await self._sets.running_count(self._owner) < self.max_concurrency
        ):
            claim = await self._sets.claim_next(
                owner=self._owner,
                lease_seconds=self.lease_seconds,
                auto_retry_limit=AUTO_RETRY_LIMIT,
            )
            if claim is None:
                break
            self._track(asyncio.create_task(self._pipeline(claim)), claim["id"])
            dispatched += 1
        return dispatched

    async def shutdown(self) -> None:
        self.running = False
        jobs = set(self._jobs)
        for task in jobs:
            task.cancel()
        started = time.monotonic()
        waiting = jobs | set(self._finishing)
        if waiting:
            _, pending = await asyncio.wait(waiting, timeout=SHUTDOWN_DRAIN_SECONDS)
        else:
            pending = set()
        forced = pending & jobs
        for task in forced:
            logger.warning("quiz_worker_shutdown_forced", set_id=self._set_id_of(task))
        logger.info(
            "quiz_worker_shutdown_drained",
            drained=len(jobs) - len(forced),
            forced=len(forced),
            took_ms=int((time.monotonic() - started) * 1000),
        )
        self._jobs.clear()
        self._leased.clear()
        await self._sets.expire_leases(self._owner)

    def _set_id_of(self, task: asyncio.Task) -> str | None:
        for set_id, (_token, owner) in self._leased.items():
            if owner is task:
                return set_id
        return None

    def stop(self) -> None:
        self.running = False


_worker: QuizGenerationWorker | None = None


def get_worker() -> QuizGenerationWorker:
    global _worker
    if _worker is None:
        _worker = QuizGenerationWorker()
    return _worker


async def process_quiz_set(set_id: str) -> None:
    await get_worker().process_quiz_set(set_id)


async def recover_stale_sets() -> int:
    return await get_worker().reconcile_once()


def schedule_generation(set_id: str) -> None:
    get_worker().schedule(set_id)


async def main() -> None:
    await get_worker().start()


if __name__ == "__main__":
    asyncio.run(main())
