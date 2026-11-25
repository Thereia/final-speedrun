"""异步题目生成 Worker：后台处理任务队列。

关键设计：
1. 从 quiz_generation_job 表轮询 pending 任务
2. 对每个任务，逐个调用 quiz_generation_service.generate_quiz_with_verification
3. 更新任务状态与进度（total_generated / total_failed）
4. 完成或失败时落库 completed_at 与 error_message

启动方式：
    python backend/workers/quiz_generation_worker.py

或由主应用后台启动（需要配置后台任务运行器，如 Celery / APScheduler）
"""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import structlog
from sqlalchemy import text, select

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from storage.database import get_session
from storage.models import QuizGenerationJob
from services.quiz_generation_service import quiz_generation_service

logger = structlog.get_logger()


class QuizGenerationWorker:
    """异步题目生成任务处理。"""

    def __init__(self, session_factory=get_session, poll_interval: int = 5):
        """
        Args:
            session_factory: 数据库会话工厂
            poll_interval: 轮询间隔（秒）
        """
        self._session = session_factory
        self.poll_interval = poll_interval
        self.running = False

    async def process_pending_job(self, job_id: str) -> None:
        """处理单个任务。

        Args:
            job_id: 任务 ID

        状态流转：pending → in_progress → completed / failed。
        每生成成功一道就落一次 quiz_ids 与进度，前端轮询能看到「7/10」而不是
        一直停在 0；某道题彻底失败（重试耗尽）时整条 job 记为 failed 并中止，
        LLM 已经不可用时继续跑只会把剩余额度也烧掉。题目本身由生成服务在成功
        路径上一次性写库，失败分支不写任何题——规范要求「不落半成品题」。
        """
        async with self._session() as session:
            # 获取任务
            stmt = select(QuizGenerationJob).where(QuizGenerationJob.id == job_id)
            result = await session.execute(stmt)
            job = result.scalar_one_or_none()

            if not job:
                logger.warning("job_not_found", job_id=job_id)
                return

            if job.status != "pending":
                logger.info(
                    "job_already_processing",
                    job_id=job_id,
                    status=job.status,
                )
                return

            # 更新状态为 in_progress
            job.status = "in_progress"
            await session.commit()

            logger.info(
                "job_started",
                job_id=job_id,
                total_requested=job.total_requested,
            )

            try:
                # request_body 是 JSONB 列：asyncpg 驱动已经反序列化成 dict，
                # 但换驱动/手工塞字符串时会是 str，两种都接住，别让 worker
                # 因为「入参还是出参」的差别把整条任务记成 failed。
                request = job.request_body or {}
                if isinstance(request, str):
                    request = json.loads(request)
                count = request.get("count", 10)
                difficulty = request.get("difficulty", "medium")
                quiz_type = request.get("quiz_type", "material_quiz")
                topic = request.get("topic")
                # 出题依据由调度的上一步决定（检索 / 指定的课件片段），worker 只
                # 原样传下去；现在没人往请求体里写它，所以是 None（凭常识出题）。
                evidence = request.get("evidence")

                # JSONB 是整列替换，不能在原列表上原地 append 后指望 ORM 发现变更
                generated_ids = list(job.quiz_ids or [])

                # 逐个生成题目
                for i in range(count):
                    try:
                        quiz = await quiz_generation_service.generate_quiz_with_verification(
                            difficulty=difficulty,
                            quiz_type=quiz_type,
                            notebook_id=str(job.notebook_id),
                            user_id=job.user_id,
                            topic=topic,
                            evidence=evidence,
                            # 一个生成任务 = 网关侧一个会话：同一批题共用一个
                            # 标识，网关才可能复用上下文；换 job_id 就是换会话
                            session_id=f"quiz-{job_id}",
                            max_retries=3,
                        )
                    except Exception as e:
                        job.status = "failed"
                        job.total_failed = (job.total_failed or 0) + 1
                        job.error_message = f"第 {i + 1}/{count} 道题生成失败：{e}"
                        job.completed_at = datetime.now(timezone.utc)
                        await session.commit()
                        logger.error(
                            "quiz_generation_failed_in_job",
                            job_id=job_id,
                            error=str(e),
                            progress=f"{i + 1}/{count}",
                        )
                        return

                    # 必须赋一个新列表：JSONB 是整列比较，原地 append 后把同一个
                    # 对象赋回去，ORM 认为值没变、不发 UPDATE，最后只留下第一条 id。
                    generated_ids = [*generated_ids, quiz["id"]]
                    job.quiz_ids = generated_ids
                    job.total_generated = len(generated_ids)
                    await session.commit()
                    logger.info(
                        "quiz_generated_in_job",
                        job_id=job_id,
                        quiz_id=quiz["id"],
                        progress=f"{i + 1}/{count}",
                    )

                job.status = "completed"
                job.error_message = None
                job.completed_at = datetime.now(timezone.utc)
                await session.commit()

                logger.info(
                    "job_completed",
                    job_id=job_id,
                    generated=len(generated_ids),
                    failed=job.total_failed,
                )
            except Exception as e:
                # 解析 request_body 这类意外错误也要给 job 一个终态，
                # 否则前端会一直轮询到一个永远 in_progress 的任务
                job.status = "failed"
                job.error_message = f"任务执行异常：{e}"
                job.completed_at = datetime.now(timezone.utc)
                await session.commit()
                logger.error("job_crashed", job_id=job_id, error=str(e))

    async def poll_pending_jobs(self) -> None:
        """轮询待处理任务。"""
        while self.running:
            try:
                async with self._session() as session:
                    # 查询所有 pending 状态的任务
                    stmt = select(QuizGenerationJob).where(
                        QuizGenerationJob.status == "pending"
                    )
                    result = await session.execute(stmt)
                    jobs = result.scalars().all()

                    if jobs:
                        logger.info("pending_jobs_found", count=len(jobs))

                        for job in jobs:
                            await self.process_pending_job(str(job.id))
                    else:
                        logger.debug("no_pending_jobs")

            except Exception as e:
                logger.error("poll_error", error=str(e))

            # 等待下一个轮询周期
            await asyncio.sleep(self.poll_interval)

    async def start(self) -> None:
        """启动 Worker。"""
        self.running = True
        logger.info("worker_started", poll_interval=self.poll_interval)

        try:
            await self.poll_pending_jobs()
        except KeyboardInterrupt:
            logger.info("worker_interrupted")
        finally:
            self.running = False
            logger.info("worker_stopped")

    def stop(self) -> None:
        """停止 Worker。"""
        self.running = False


# 全局单例
_worker: QuizGenerationWorker | None = None


def get_worker() -> QuizGenerationWorker:
    """获取全局 Worker 实例。"""
    global _worker
    if _worker is None:
        _worker = QuizGenerationWorker()
    return _worker


async def process_pending_job(job_id: str) -> None:
    """模块级入口：API 用 asyncio.create_task 呼它，测试里可以整体替换成空实现。

    只在被调用时才拿单例，import 本模块不会建连接、也不会启动轮询——
    否则测试导入 worker 就会拖起一个连生产库的后台循环。
    """
    await get_worker().process_pending_job(job_id)


async def main() -> None:
    """启动 Worker 的入口。"""
    worker = get_worker()
    await worker.start()


if __name__ == "__main__":
    asyncio.run(main())
