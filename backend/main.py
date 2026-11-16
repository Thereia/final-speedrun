from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from contextlib import asynccontextmanager
from storage.database import init_db, close_db
from storage.redis_client import init_redis, close_redis
from api.documents import router as documents_router
from api.chat import router as chat_router
from api.preferences import router as preferences_router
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
    yield
    logger.info("application_shutdown")
    await close_db()
    await close_redis()


app = FastAPI(
    title="Final Speedrun",
    description="多路径智能学习系统 - LangGraph + FastAPI + PostgreSQL",
    version="1.0.0",
    lifespan=lifespan,
)

# CORS 必须在挂载路由/静态文件之前注册（开发时前端跑在 Vite 5173 端口）
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 挂载路由（统一 /api 前缀，避免生产环境与前端路由冲突）
app.include_router(documents_router, prefix="/api")
app.include_router(chat_router, prefix="/api")
app.include_router(preferences_router, prefix="/api")


@app.get("/api/health")
async def health():
    return {"status": "healthy"}


# 生产环境：前端走 pnpm build 输出到 backend/frontend/dist，由后端同源托管
# 开发时（SERVE_FRONTEND 未设置）不挂载，前端由 Vite dev server 提供
if os.getenv("SERVE_FRONTEND", "false").lower() == "true":
    from fastapi.staticfiles import StaticFiles

    app.mount("/", StaticFiles(directory="frontend/dist", html=True), name="frontend")
