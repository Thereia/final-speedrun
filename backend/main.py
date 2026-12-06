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
from middleware.error_handler import setup_exception_handlers
from middleware.rate_limit import RateLimitMiddleware
from middleware.request_id import RequestIDMiddleware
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
    # 界面填过的模型配置在库里，启动时装进内存覆盖层（.env 之上）
    try:
        from modules.settings.service import load_overrides

        await load_overrides()
    except Exception as exc:  # 读不到就当没填过，别拖垮启动
        logger.warning("model_settings_unavailable", error=str(exc))
    # 清理上次上传失败留下的孤儿文件（解析器在失败路径上不释放句柄，删不掉）
    try:
        from modules.files.service import sweep_orphan_files

        swept = await sweep_orphan_files()
        if swept:
            logger.info("orphan_files_swept_on_startup", count=swept)
    except Exception as exc:  # 清扫失败不能拖垮启动
        logger.warning("orphan_file_sweep_unavailable", error=str(exc))
    # 出题 worker：先扫超租约的 running 再进轮询。进程被杀时管线来不及写终态，
    # 只有扫描能把它捞回来（规格 §3）。
    # 起不来（连不上库、开关关着）只记一条日志，不影响接口本身可用。
    worker = None
    worker_task = None
    settings = get_settings()
    if settings.quiz_worker_enabled:
        try:
            from workers.quiz_generation_worker import QuizGenerationWorker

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
    # 在途管线：取消 + 等它们真停下 + 把本进程的租约置过期（下次启动立刻接手）。
    # 必须赶在 close_db() 之前——置过期要用连接。
    if worker is not None:
        try:
            await worker.shutdown()
        except Exception as exc:  # pragma: no cover - 关停失败不该拖住退出
            logger.warning("quiz_worker_shutdown_failed", error=str(exc))
    # 取消触发的「已中断」写库是独立任务，退出前等它落地
    from agent.runner import drain_background_writes

    await drain_background_writes()
    # 在途判卷（Q5c）：取消 + **等到退出**。只 cancel 不 await 的话，任务会带着
    # 未提交事务活到 close_db() 之后，日志里一批「Event loop is closed」。
    # 必须排在这里：上面等完写库、下面才关引擎。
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

# 全局异常统一收敛成 {code, message, trace_id}
setup_exception_handlers(app)

# 中间件执行顺序：RequestID（最外）→ RateLimit → CORS（最内）。
# Starlette 的 add_middleware 是后来居上，所以这里按“内层先 add”的相反顺序写：
# 最后 add 的 RequestIDMiddleware 最先执行，trace_id 才能被限流 429 和全局异常读到。
# CORS 保持注册在路由/静态文件之前（Starlette 要求中间件在挂载前注册）。
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(RateLimitMiddleware)
app.add_middleware(RequestIDMiddleware)

# 挂载路由（统一 /api 前缀，避免生产环境与前端路由冲突）
# 本地形态不挂登录/注册/改密那一组：单用户，前端启动时问 /api/runtime 就知道跳过登录页。
# 线上照旧整组挂上，鉴权代码一行未改。
auth_enabled = AUTH_ENABLED
if auth_enabled:
    app.include_router(auth_router, prefix="/api")
app.include_router(runtime_router, prefix="/api")
app.include_router(settings_router, prefix="/api")
app.include_router(chat_router, prefix="/api")
# 笔记本模型（对话也挂在笔记本下：/api/notebooks/{id}/chat[/stream]）
app.include_router(notebooks_router, prefix="/api")
app.include_router(notebook_files_router, prefix="/api")
# 题目集功能（B 阶段）
app.include_router(quizzes_router, prefix="/api")
# 试题集（产物区唯一实体；旧的 /quizzes 与 generate-job 保留兼容）
app.include_router(quiz_sets_router, prefix="/api")


@app.get("/api/health")
async def health():
    return {"status": "healthy"}


# 生产环境：前端走 pnpm build 输出到 backend/frontend/dist，由后端同源托管
# 开发时（SERVE_FRONTEND 未设置）不挂载，前端由 Vite dev server 提供
if os.getenv("SERVE_FRONTEND", "false").lower() == "true":
    from fastapi.staticfiles import StaticFiles

    app.mount("/", StaticFiles(directory="frontend/dist", html=True), name="frontend")


def main() -> None:
    """启动入口，对应 Spring Boot 的 main()：IDE 里右键 main.py 即可运行。

    注意关停：出题 worker 的 drain 跑在 lifespan 的 `yield` 之后，**拿不到** uvicorn
    的 `--timeout-graceful-shutdown`（那个参数只等它自己登记的 HTTP 请求任务）。用
    `scripts/dev.ps1` 起会先发关闭信号、再等 15 秒才强制结束；IDE 的停止按钮往往是
    直接杀进程，卡在途的卡片会留在 `running`，靠下次启动的租约回收接手。
    """
    import uvicorn

    # 传 "main:app" 而不是 app 对象，否则 reload 不生效
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)


if __name__ == "__main__":
    main()
