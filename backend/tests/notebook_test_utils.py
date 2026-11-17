"""新模型（notebooks / files / chunks）测试的共用夹具。

不是 pytest 测试文件（文件名不带 test_），不会被收集。
这里刻意用真实 PostgreSQL：去重靠唯一约束、引用计数靠 SQL 计数，
用假 session 顶替会把被测语义一起顶掉。

用法：
    from notebook_test_utils import db_available, make_db, make_client, ...

数据库不可达时由各测试模块的 pytestmark 统一 skip。
"""

from __future__ import annotations

import os
import socket
import sys
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
os.chdir(BACKEND_ROOT)
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

if not (BACKEND_ROOT / ".env").exists():
    os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost:5432/test")
    os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
    os.environ.setdefault("ZHIPU_API_KEY", "test-key")
    os.environ.setdefault("SECRET_KEY", "test-secret")


def db_available() -> bool:
    """真实 PostgreSQL 是否可达（连接超时 1s，避免拖慢测试）。"""
    try:
        from sqlalchemy.engine import make_url

        from config import get_settings

        url = make_url(get_settings().database_url)
        with socket.create_connection((url.host or "localhost", url.port or 5432), timeout=1):
            return True
    except Exception:
        return False


def unique_user(prefix: str = "t_nb") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def headers_for(user_id: str) -> dict[str, str]:
    from auth.jwt import create_access_token

    token, _jti = create_access_token(user_id)
    return {"Authorization": f"Bearer {token}"}


class StubEmbedding:
    """替换真实 embedding API，并记录调用次数用于「去重不重算」断言。"""

    def __init__(self) -> None:
        self.batch_calls = 0
        self.text_calls = 0

    def embed_batch(self, texts):
        self.batch_calls += 1
        return [[0.01] * 2048 for _ in texts]

    def embed_text(self, text):
        self.text_calls += 1
        return [0.01] * 2048


class FakeRedis:
    """鉴权/限流只需要极少几个方法；语义对齐 decode_responses=True。"""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.counters: dict[str, int] = {}

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value, ex=None):
        self.values[key] = value
        return True

    async def setex(self, key, ttl, value):
        self.values[key] = value
        return True

    async def delete(self, *keys):
        for key in keys:
            self.values.pop(key, None)
        return 0

    async def exists(self, key):
        return 1 if key in self.values else 0

    async def incr(self, key):
        self.counters[key] = self.counters.get(key, 0) + 1
        return self.counters[key]

    async def expire(self, key, ttl):
        return True


@asynccontextmanager
async def make_db():
    """每个测试独立的 NullPool 引擎，避免连接池跨事件循环复用。

    yields 一个 session 工厂（async context manager），提交/回滚语义与
    storage.database.get_session 一致。
    """
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    from config import get_settings

    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    maker = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def session_factory():
        async with maker() as session:
            try:
                yield session
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    try:
        yield session_factory
    finally:
        await engine.dispose()


async def fetch_all(session_factory, sql: str, params: dict | None = None):
    from sqlalchemy import text

    async with session_factory() as session:
        return (await session.execute(text(sql), params or {})).mappings().all()


async def fetch_scalar(session_factory, sql: str, params: dict | None = None):
    from sqlalchemy import text

    async with session_factory() as session:
        return (await session.execute(text(sql), params or {})).scalar_one()


async def execute(session_factory, sql: str, params: dict | None = None):
    from sqlalchemy import text

    async with session_factory() as session:
        return await session.execute(text(sql), params or {})


async def cleanup_user(session_factory, user_id: str) -> None:
    """清掉某测试用户在新模型里的全部数据。

    旧表（documents / document_chunks）已被迁移 002 删除，但迁移测试会临时建回
    来造数据，所以这里按「表在才删」处理，不做硬假设。
    """
    from sqlalchemy import text

    statements = [
        "DELETE FROM messages WHERE conversation_id IN "
        "(SELECT id FROM conversations WHERE notebook_id IN "
        "(SELECT id FROM notebooks WHERE user_id = :uid))",
        "DELETE FROM conversations WHERE notebook_id IN "
        "(SELECT id FROM notebooks WHERE user_id = :uid)",
        "DELETE FROM notebook_files WHERE notebook_id IN "
        "(SELECT id FROM notebooks WHERE user_id = :uid)",
        "DELETE FROM chunks WHERE file_id IN "
        "(SELECT id FROM files WHERE user_id = :uid)",
        "DELETE FROM files WHERE user_id = :uid",
        "DELETE FROM notebooks WHERE user_id = :uid",
    ]
    async with session_factory() as session:
        for sql in statements:
            await session.execute(text(sql), {"uid": user_id})

        # 迁移测试可能会把旧表建回来（见 tests/test_migrations_legacy.py 的造数逻辑）
        for table, column in (("document_chunks", "user_id"), ("documents", "user_id")):
            exists = (
                await session.execute(text("SELECT to_regclass(:name)"), {"name": table})
            ).scalar()
            if exists is not None:
                await session.execute(
                    text(f"DELETE FROM {table} WHERE {column} = :uid"), {"uid": user_id}
                )


@asynccontextmanager
async def make_client(monkeypatch, session_factory, file_store_dir, stub=None):
    """构造注入测试 session/存储的 API 客户端，并替换路由里的服务单例。"""
    from parsers.ingestion import FileIngestionService
    from services.file_service import FileService
    from services.notebook_service import NotebookService

    from api import files as files_module
    from api import notebooks as notebooks_module
    from main import app

    stub = stub or StubEmbedding()

    notebook_service = NotebookService(
        session_factory=session_factory, file_store_dir=file_store_dir
    )
    ingestion_service = FileIngestionService(
        embedding_service=stub, session_factory=session_factory
    )
    file_service = FileService(
        notebook_service=notebook_service,
        ingestion_service=ingestion_service,
        session_factory=session_factory,
        file_store_dir=file_store_dir,
    )

    monkeypatch.setattr(notebooks_module, "notebook_service", notebook_service)
    monkeypatch.setattr(files_module, "file_service", file_service)

    # 鉴权（黑名单查询）与限流都要 Redis；测试里用内存替身
    from storage import redis_client as redis_module

    monkeypatch.setattr(redis_module, "redis_client", FakeRedis())

    from httpx import ASGITransport, AsyncClient

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client, notebook_service, file_service, stub


@asynccontextmanager
async def make_services(monkeypatch, session_factory, file_store_dir, stub=None):
    """不经过 HTTP 的纯服务夹具（dedup / 引用计数测试更直接）。"""
    from parsers.ingestion import FileIngestionService
    from services.file_service import FileService
    from services.notebook_service import NotebookService

    stub = stub or StubEmbedding()
    notebook_service = NotebookService(
        session_factory=session_factory, file_store_dir=file_store_dir
    )
    file_service = FileService(
        notebook_service=notebook_service,
        ingestion_service=FileIngestionService(
            embedding_service=stub, session_factory=session_factory
        ),
        session_factory=session_factory,
        file_store_dir=file_store_dir,
    )
    yield notebook_service, file_service, stub


def docx_bytes() -> bytes:
    """测试用 DOCX（真实解析，约 3 个切片；embedding 已被 stub 掉）。"""
    return (BACKEND_ROOT / "tests" / "fixtures" / "os-ch3-scheduling.docx").read_bytes()
