from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from contextlib import asynccontextmanager
import asyncio
import contextlib
from config import get_settings
from storage.database import init_db, close_db
from storage.redis_client import init_redis, close_redis
from modules.auth.api import router as auth_router
from modules.chat.api import router as chat_router
from modules.notebook.api import router as notebooks_router
from modules.files.api import router as notebook_files_router
from modules.quiz.api_quizzes import router as quizzes_router
from modules.runtime.api import router as runtime_router
from modules.settings.api import router as settings_router
from modules.auth.gate import AUTH_ENABLED
from modules.quiz.api_sets import router as quiz_sets_router
from infra.middleware.error_handler import setup_exception_handlers
from infra.middleware.rate_limit import RateLimitMiddleware
from infra.middleware.request_id import RequestIDMiddleware
import os
import structlog

structlog.configure(
    processors=[
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.JSONRenderer(),
    ],
    logger_factory=structlog.PrintLoggerFactory(),
)

logger = structlog.get_logger()


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("application_startup")
    await init_db()
    await init_redis()
    try:
        from modules.settings.service import load_overrides

        await load_overrides()
    except Exception as exc:
        logger.warning("model_settings_unavailable", error=str(exc))
    try:
        from modules.files.service import sweep_orphan_files

        swept = await sweep_orphan_files()
        if swept:
            logger.info("orphan_files_swept_on_startup", count=swept)
    except Exception as exc:
        logger.warning("orphan_file_sweep_unavailable", error=str(exc))
    worker = None
    worker_task = None
    settings = get_settings()
    if settings.quiz_worker_enabled:
        try:
            from modules.quiz.worker import QuizGenerationWorker

            worker = QuizGenerationWorker(
                poll_interval=settings.quiz_worker_poll_interval_s,
                lease_seconds=settings.quiz_worker_lease_seconds,
                max_concurrency=settings.quiz_worker_max_concurrency,
            )
            worker_task = asyncio.create_task(worker.start())
        except Exception as exc:  # pragma: no cover - 装配失败才走到
            logger.warning("quiz_worker_unavailable", error=str(exc))
    else:
        logger.info("quiz_worker_disabled")
    yield
    logger.info("application_shutdown")
    if worker_task is not None:
        worker_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await worker_task
    if worker is not None:
        try:
            await worker.shutdown()
        except Exception as exc:  # pragma: no cover - 关停失败不该拖住退出
            logger.warning("quiz_worker_shutdown_failed", error=str(exc))
    from modules.chat.agent.runner import drain_background_writes

    await drain_background_writes()
    from modules.quiz.scheduler import drain_judge_tasks

    await drain_judge_tasks()
    await close_db()
    await close_redis()


app = FastAPI(
    title="Final Speedrun",
    description="多路径智能学习系统 - LangGraph + FastAPI + PostgreSQL",
    version="1.0.0",
    lifespan=lifespan,
)

setup_exception_handlers(app)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(RateLimitMiddleware)
app.add_middleware(RequestIDMiddleware)

auth_enabled = AUTH_ENABLED
if auth_enabled:
    app.include_router(auth_router, prefix="/api")
app.include_router(runtime_router, prefix="/api")
app.include_router(settings_router, prefix="/api")
app.include_router(chat_router, prefix="/api")
app.include_router(notebooks_router, prefix="/api")
app.include_router(notebook_files_router, prefix="/api")
app.include_router(quizzes_router, prefix="/api")
app.include_router(quiz_sets_router, prefix="/api")


@app.get("/api/health")
async def health():
    return {"status": "healthy"}


if os.getenv("SERVE_FRONTEND", "false").lower() == "true":
    from fastapi.staticfiles import StaticFiles

    app.mount("/", StaticFiles(directory="frontend/dist", html=True), name="frontend")


def main() -> None:
    import uvicorn

    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)


if __name__ == "__main__":
    main()
