"""试题集生成 Worker：把 pending / 可重试的套卡跑成题。

## 状态怎么流动（规格 §3）

worker 是唯一把套卡推成 `running` 的角色：接手时用一次条件 UPDATE
（`transition(QUIZ_SET_CLAIMABLE → running)`）抢卡，抢不到就直接返回。所以
「接口排期两次」「轮询器与接口同时动手」都不会跑出两个生成。

收尾时按生成数判定三态（completed / partial / failed）。**某一题失败不中止整批**：
规格 §1 要的正是「部分失败」，继续跑剩下的题，最后落成 partial 并带上失败原因。

## 自动重试（规格 §7）

- 只对 `failed` 生效，最多 1 次，不退避，立刻重跑
- 只补 `requested_count - generated_count` 的部分：已成功的题不会重出
- `partial` 不自动重试（等用户决定要不要补）
- 每次自动重试写一条日志（第几次、补几道、最近一次失败原因）
- 计数口径：从 `failed` 迁到 `running` 就把 `auto_retries_used` 加一。
  用户点「重试」走的是同一条迁移，也计一次——自动路径靠这个数封顶，
  用户路径不受它限制（fill-failures 只看状态）

## 按勾选的资料出题（docs/quiz-gen-from-materials.md §3–§4）

套卡上有 `source_file_ids`（接口校验后落库的那几份文件）时，跑题目前先做一次
资料准备：抽样 → 提炼知识点并落库 → 按「一题一点、同点最多 2 题」排出计划。
计划是内存里的列表，不落库：它由「知识点 + 已出题计数」算出来，重跑一次就重算
一次（补缺额时接着上次的计数排，不会把前几个点出到第三遍）。

知识点提炼失败（推理型网关把预算全花在思考上、回不了 JSON）时**降级**：跳过
知识点，按抽样片段直接出题（题目 `knowledge_point_id` 为 NULL），并把
「知识点提炼失败，已降级」写进 `error_message`。一张卡出 0 道是最差的结果，
所以这里宁可少一层结构也不让整批崩。

没勾资料的套卡（老卡、直接建卡的调用方）保持改造前的凭常识出题路径。

## 租约与启动扫描

`heartbeat_at` 每生成一道题刷一次。进程被杀时管线没机会写终态，套卡就永远停在
`running`；启动扫描只看「心跳超过 10 分钟」的行，把它们判成 `interrupted`。
没超租约的不动：那可能是另一个进程正在跑（多 worker 的常态）。

启动方式：

    python backend/workers/quiz_generation_worker.py

常驻轮询器由 `main.py` 的 lifespan 拉起（`QUIZ_WORKER_ENABLED=false` 可关，
测试与一次性脚本不该起它）。
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import structlog

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from domain import (
    QUIZ_SET_CLAIMABLE,
    QUIZ_SET_FAILED,
    QUIZ_SET_INTERRUPTED,
    QUIZ_SET_RUNNING,
)
from services.quiz_generation_service import (
    MAX_QUIZZES_PER_POINT,
    quiz_generation_service,
)
from services.quiz_set_service import quiz_set_service
from storage.database import get_session

logger = structlog.get_logger()

# 租约：running 的套卡超过这么久没心跳，就认为跑它的进程已经不在了
LEASE_SECONDS = 10 * 60

# 自动重试上限：最多 1 次（规格 §7）。烧的是真额度，宁少不多。
AUTO_RETRY_LIMIT = 1

# 给用户看的失败原因要短：卡片上是一条短句，不是堆栈
_ERROR_MESSAGE_LIMIT = 200


def _brief(error: object) -> str:
    text = str(error).replace("\n", " ").strip()
    return text[:_ERROR_MESSAGE_LIMIT]


class QuizGenerationWorker:
    """异步试题集生成 worker。"""

    def __init__(
        self,
        session_factory=get_session,
        sets=None,
        generation=None,
        poll_interval: float = 5,
        lease_seconds: int = LEASE_SECONDS,
    ) -> None:
        """
        Args:
            session_factory: 数据库会话工厂
            sets: 套卡用例服务（默认全局单例，测试可注入）
            generation: 出题服务（默认全局单例，测试可注入替身，永不联网）
            poll_interval: 轮询间隔（秒）
            lease_seconds: 租约秒数（启动扫描用）
        """
        self._session = session_factory
        self._sets = sets or quiz_set_service
        self._generation = generation or quiz_generation_service
        self.poll_interval = poll_interval
        self.lease_seconds = lease_seconds
        self.running = False

    # ------------------------------------------------------------------
    # 单张套卡
    # ------------------------------------------------------------------

    async def process_quiz_set(self, set_id: str) -> None:
        """跑一张套卡：抢卡 → 生成缺额 → 收尾 → （必要时）自动重试一次。"""
        if not await self._claim(set_id):
            logger.info("quiz_set_not_claimable", set_id=str(set_id))
            return

        await self._run_pipeline(set_id)

        snapshot = await self._snapshot(set_id)
        if snapshot is None or snapshot["status"] != QUIZ_SET_FAILED:
            return
        if (snapshot["auto_retries_used"] or 0) >= AUTO_RETRY_LIMIT:
            return

        # 立刻重跑：规则要求不退避；只对 failed，partial 等用户决定
        if not await self._claim(set_id):
            return
        logger.info(
            "quiz_set_auto_retry",
            set_id=str(set_id),
            attempt=(snapshot["auto_retries_used"] or 0) + 1,
            missing=max(snapshot["requested_count"] - snapshot["generated_count"], 0),
            last_error=snapshot["error_message"],
        )
        await self._run_pipeline(set_id)

    async def _claim(self, set_id: str) -> bool:
        """条件 UPDATE 抢卡；只有真的抢到才继续，重复排期在这里变成空操作。"""
        snapshot = await self._snapshot(set_id)
        if snapshot is None:
            return False

        now = datetime.now(timezone.utc)
        fields: dict = {"started_at": now, "heartbeat_at": now, "error_message": None}
        if snapshot["status"] == QUIZ_SET_FAILED:
            # 从 failed 起跑就是一次重试（自动或用户点的），计数统一在这里加
            fields["auto_retries_used"] = (snapshot["auto_retries_used"] or 0) + 1

        claimed = await self._sets.transition(
            set_id, QUIZ_SET_CLAIMABLE, QUIZ_SET_RUNNING, **fields
        )
        if claimed:
            logger.info(
                "quiz_set_claimed",
                set_id=str(set_id),
                from_status=snapshot["status"],
                generated=snapshot["generated_count"],
                requested=snapshot["requested_count"],
            )
        return claimed

    async def _run_pipeline(self, set_id: str) -> None:
        """只生成缺额，逐题落库并刷计数；某题失败继续下一题。

        勾过资料的套卡（`source_file_ids` 非空且来源是课件）先做一次资料准备：
        抽样 → 提炼知识点 → 排出一题一个知识点的计划。计划算出来的第 i 项就是
        第 i 道题的出题依据；计划比缺额短时少出题（同一知识点最多 2 题，§8），
        收尾时按实际生成数落成 partial 并带上原因。

        没勾资料的套卡（老卡、直接建卡的调用方）保持改造前的凭常识出题。
        """
        try:
            snapshot = await self._snapshot(set_id)
            if snapshot is None:
                return

            requested = snapshot["requested_count"]
            generated = snapshot["generated_count"] or 0
            failed = snapshot["failed_count"] or 0
            last_error = snapshot["error_message"]
            missing = max(requested - generated, 0)

            logger.info(
                "quiz_set_pipeline_started",
                set_id=str(set_id),
                requested=requested,
                generated=generated,
                missing=missing,
            )

            # 先算计划再进循环：每道题都去提炼一次知识点等于把额度烧在重复劳动上
            prepared = await self._prepare_sources(set_id, snapshot, missing)
            sources = prepared["sources"] if prepared else None
            note = prepared["note"] if prepared else None
            if sources is not None and len(sources) < missing:
                missing = len(sources)
                last_error = (
                    f"课件里只提炼出 {len(sources)} 个可出题的知识点"
                    f"（每个知识点最多 {MAX_QUIZZES_PER_POINT} 题），本次只出 {missing} 道"
                )

            # 防重复的题干只有「按资料出题」才用得上：凭常识出题那条路径的 prompt
            # 保持改造前的形状，不为它多查一次库
            asked: list[str] = await self._asked_questions(set_id) if sources else []

            for index in range(missing):
                await self._sets.update_fields(
                    set_id, heartbeat_at=datetime.now(timezone.utc)
                )
                source = sources[index] if sources else None
                try:
                    quiz = await self._generation.generate_quiz_with_verification(
                        set_id=set_id,
                        difficulty=snapshot["difficulty"] or "medium",
                        # 一套题 = 网关侧一个会话：同一批共用标识，网关才可能复用上下文
                        session_id=f"quiz-{set_id}",
                        # 有知识点就有支撑片段；没有就是凭常识出题（evidence=None）
                        knowledge_point=source["knowledge_point"] if source else None,
                        evidence=source["evidence"] if source else None,
                        avoid_questions=asked,
                    )
                except Exception as exc:  # noqa: BLE001 —— 单题失败不该中止整批
                    failed += 1
                    last_error = (
                        f"第 {generated + failed}/{requested} 道题生成失败："
                        f"{_brief(exc)}"
                    )
                    await self._sets.update_fields(
                        set_id,
                        failed_count=failed,
                        error_message=last_error,
                        heartbeat_at=datetime.now(timezone.utc),
                    )
                    logger.error(
                        "quiz_set_quiz_failed",
                        set_id=str(set_id),
                        attempted=generated + failed,
                        requested=requested,
                        error=str(exc),
                    )
                    continue

                generated += 1
                question = (quiz or {}).get("question")
                if question:
                    # 已生成的题干进下一题的 prompt：同一批题不能换个说法再出一遍
                    asked.append(question)
                await self._sets.update_fields(
                    set_id,
                    generated_count=generated,
                    heartbeat_at=datetime.now(timezone.utc),
                )
                logger.info(
                    "quiz_set_quiz_generated",
                    set_id=str(set_id),
                    generated=generated,
                    requested=requested,
                )

            await self._sets.finish(
                set_id,
                generated_count=generated,
                requested_count=requested,
                # 降级说明即便题都出成了也要写进去：用户得知道「这套没有知识点」
                error_message=(
                    note
                    if generated >= requested
                    else f"{note}；{last_error}" if note else last_error
                ),
            )
        except Exception as exc:  # noqa: BLE001 —— 收尾异常也要给套卡一个终态
            logger.error(
                "quiz_set_pipeline_crashed", set_id=str(set_id), error=str(exc)
            )
            await self._fail_quietly(set_id, exc)

    async def _prepare_sources(
        self, set_id: str, snapshot: dict, missing: int
    ) -> dict | None:
        """勾过资料的套卡 → 出题计划（`{"sources", "note"}`）；否则 None（凭常识出题）。

        `note` 非空表示知识点提炼失败、已降级为按片段出题（题目没有知识点指向）。
        """
        file_ids = snapshot.get("source_file_ids") or []
        if snapshot.get("source") != "material" or not file_ids:
            return None

        # 出题服务可能被替换成只实现 generate_* 的替身（测试、定制部署）：
        # 没有资料准备能力时退回凭常识出题，别把整张卡判死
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
        )

    async def _asked_questions(self, set_id: str) -> list[str]:
        """这套已经出过的题干（补缺额时也要带上，否则补出来的可能是重复题）。"""
        from sqlalchemy import text

        async with self._session() as session:
            rows = (
                await session.execute(
                    text(
                        "SELECT question FROM quizzes WHERE set_id = :set_id "
                        "ORDER BY created_at, id"
                    ),
                    {"set_id": uuid.UUID(str(set_id))},
                )
            ).scalars().all()
        return [row for row in rows if row]

    async def _fail_quietly(self, set_id: str, error: object) -> None:
        """兜底：把还在 running 的套卡记成 failed。失败也不抛，worker 不能因此停摆。"""
        try:
            await self._sets.transition(
                set_id,
                (QUIZ_SET_RUNNING,),
                QUIZ_SET_FAILED,
                error_message=_brief(error),
                completed_at=datetime.now(timezone.utc),
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("quiz_set_fail_quietly_error", set_id=str(set_id), error=str(exc))

    async def _snapshot(self, set_id: str) -> dict | None:
        """读一行套卡；被删掉的返回 None（worker 不该因为一张卡消失而崩）。"""
        from exceptions import NotFoundException

        try:
            return await self._sets.snapshot(set_id)
        except NotFoundException:
            return None

    # ------------------------------------------------------------------
    # 启动扫描 / 轮询
    # ------------------------------------------------------------------

    async def recover_stale_sets(self) -> int:
        """把超租约的 running 判成 interrupted（进程被杀时管线来不及写终态）。"""
        recovered = 0
        now = datetime.now(timezone.utc)
        for set_id in await self._sets.stale_running_ids(self.lease_seconds):
            if await self._sets.transition(
                set_id,
                (QUIZ_SET_RUNNING,),
                QUIZ_SET_INTERRUPTED,
                error_message="上次生成中断",
                completed_at=now,
            ):
                recovered += 1

        if recovered:
            logger.info("quiz_set_stale_recovered", count=recovered)
        return recovered

    async def poll_pending_sets(self) -> None:
        """轮询待跑与「失败但还能自动重试」的套卡。"""
        while self.running:
            try:
                for set_id in await self._sets.claimable_ids(AUTO_RETRY_LIMIT):
                    if not self.running:
                        break
                    await self.process_quiz_set(set_id)
            except Exception as exc:  # noqa: BLE001 —— 轮询出点问题不能停下循环
                logger.error("quiz_worker_poll_error", error=str(exc))

            await asyncio.sleep(self.poll_interval)

    async def start(self) -> None:
        """启动：先扫超租约的残留，再进轮询。"""
        self.running = True
        logger.info("quiz_worker_started", poll_interval=self.poll_interval)

        try:
            await self.recover_stale_sets()
            await self.poll_pending_sets()
        except KeyboardInterrupt:
            logger.info("quiz_worker_interrupted")
        finally:
            self.running = False
            logger.info("quiz_worker_stopped")

    def stop(self) -> None:
        """停止轮询（下一轮 sleep 结束时退出）。"""
        self.running = False


# 全局单例
_worker: QuizGenerationWorker | None = None


def get_worker() -> QuizGenerationWorker:
    """获取全局 Worker 实例。"""
    global _worker
    if _worker is None:
        _worker = QuizGenerationWorker()
    return _worker


async def process_quiz_set(set_id: str) -> None:
    """模块级入口：接口用 asyncio.create_task 呼它，测试里可以整体替换成空实现。

    只在被调用时才拿单例，import 本模块不会建连接、也不会启动轮询。
    """
    await get_worker().process_quiz_set(set_id)


async def recover_stale_sets() -> int:
    """模块级入口：main.py 启动时扫一遍超租约的 running。"""
    return await get_worker().recover_stale_sets()


# asyncio 只对任务持弱引用：不自己留一份，正在跑的生成任务可能在 GC 时被回收，
# 表现成「套卡一直 pending」。done 回调负责清理，避免集合无限增长。
_background_jobs: set[asyncio.Task] = set()


def schedule_generation(set_id: str) -> None:
    """把一张套卡的生成排到后台，立刻返回给调用方。

    出题要调 LLM（每题最多 6 次），同步等会把请求拖到分钟级。这里按模块属性
    取 ``process_quiz_set``，测试里把它换成空实现即可整体跳过生成、不联网。
    真正把套卡推成 running 的仍是 worker 的条件 UPDATE，所以重复排期无害。
    """
    try:
        task = asyncio.create_task(process_quiz_set(set_id))
    except RuntimeError:
        # 没有事件循环（同步脚本里直接调）→ 只能靠轮询器或调用方手动跑
        logger.warning("quiz_set_generation_not_scheduled", set_id=set_id)
        return

    _background_jobs.add(task)

    def _done(finished: asyncio.Task) -> None:
        _background_jobs.discard(finished)
        # 后台任务的异常不会有人 await，必须在这里落日志，否则只会看到
        # "Task exception was never retrieved" 而不知道是哪张套卡挂了
        if not finished.cancelled() and finished.exception() is not None:
            logger.error(
                "quiz_set_generation_crashed",
                set_id=set_id,
                error=str(finished.exception()),
            )

    task.add_done_callback(_done)


async def main() -> None:
    """启动 Worker 的入口。"""
    await get_worker().start()


if __name__ == "__main__":
    asyncio.run(main())
