from fastapi import FastAPI
from contextlib import asynccontextmanager
from storage.database import init_db, close_db
from storage.redis_client import init_redis, close_redis
from api.documents import router as documents_router
from api.chat import router as chat_router
from api.preferences import router as preferences_router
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
    title="Course Learning Agent",
    description="多路径智能学习系统 - LangGraph + FastAPI + PostgreSQL",
    version="1.0.0",
    lifespan=lifespan,
)

# 挂载路由
app.include_router(documents_router)
app.include_router(chat_router)
app.include_router(preferences_router)


@app.get("/health")
async def health():
    return {"status": "healthy"}
