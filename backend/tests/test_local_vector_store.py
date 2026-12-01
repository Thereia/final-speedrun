"""本地向量检索（SQLite + Python 余弦）的契约。

线上那条路径（pgvector 的 ``<=>``）由 integration 用例守着；这个文件只管新增的
本地实现：同样的数据、同样的查询，它取回来的东西是否正确。

不测分数的小数位：pgvector 用 float4、这里用 float32/numpy，末位本来就会差。
测的是「谁排前面」「该过滤的有没有被过滤」。
"""

from __future__ import annotations

import uuid

import pytest
import pytest_asyncio
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from storage import dialect
from storage.models import Base, Chunk, DocumentFile, Notebook, NotebookFile
from storage.vector_store import LocalVectorStore, PgVectorStore, build_vector_store


@pytest_asyncio.fixture
async def sqlite_factory():
    from dialect_test_utils import sqlite_dialect

    with sqlite_dialect():
        engine, factory = await _make_factory()
        try:
            yield factory
        finally:
            await engine.dispose()


async def _make_factory():
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _fk(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    from storage.sqlite_bind import install as install_sqlite_bind

    install_sqlite_bind(engine)

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    maker = async_sessionmaker(engine, expire_on_commit=False)

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def factory():
        async with maker() as session:
            try:
                yield session
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    return engine, factory


async def _seed(factory, *, enabled: bool = True) -> tuple[str, str, dict]:
    """一本笔记本、一份课件、三块文本。返回 (notebook_id, file_id, 已知向量)。"""
    notebook_id = uuid.uuid4()
    file_id = uuid.uuid4()
    close = [1.0, 0.0, 0.0]
    middle = [0.8, 0.6, 0.0]
    far = [0.0, 1.0, 0.0]

    async with factory() as session:
        session.add(Notebook(id=notebook_id, user_id="local", title="nb"))
        session.add(
            DocumentFile(
                id=file_id,
                user_id="local",
                sha256="0" * 64,
                original_filename="讲义.docx",
                doc_type="docx",
                category="material",
                file_path="uploads/讲义.docx",
                size=10,
            )
        )
        # 手工指定 id 时 SQLAlchemy 不知道插入顺序，逐段 flush 保证父行先落
        await session.flush()
        session.add(
            NotebookFile(
                id=uuid.uuid4(),
                notebook_id=notebook_id,
                file_id=file_id,
                is_enabled=enabled,
            )
        )
        await session.flush()
        for index, (content, vector) in enumerate(
            [("最近的一块", close), ("中间的一块", middle), ("很远的一块", far)]
        ):
            session.add(
                Chunk(
                    id=uuid.uuid4(),
                    file_id=file_id,
                    chunk_index=index,
                    content=content,
                    embedding=vector,
                    page_number=index + 1,
                )
            )
        await session.commit()

    return str(notebook_id), str(file_id), {"close": close}


@pytest.mark.asyncio
async def test_search_orders_by_similarity(sqlite_factory):
    notebook_id, _, _ = await _seed(sqlite_factory)
    store = LocalVectorStore(session_factory=sqlite_factory)

    rows = await store.search([1.0, 0.0, 0.0], notebook_id, "local", limit=3)

    assert [row["content"] for row in rows] == ["最近的一块", "中间的一块", "很远的一块"]
    assert rows[0]["score"] == pytest.approx(1.0, abs=1e-5)
    assert rows[1]["score"] == pytest.approx(0.8, abs=1e-5)
    assert rows[2]["score"] == pytest.approx(0.0, abs=1e-5)
    # 返回形状必须与 PgVectorStore 一致，上层按这几个键取值
    assert set(rows[0]) == {
        "content",
        "page_number",
        "chunk_index",
        "file_id",
        "doc_title",
        "score",
    }
    assert rows[0]["doc_title"] == "讲义.docx"


@pytest.mark.asyncio
async def test_limit_is_respected(sqlite_factory):
    notebook_id, _, _ = await _seed(sqlite_factory)
    store = LocalVectorStore(session_factory=sqlite_factory)

    rows = await store.search([1.0, 0.0, 0.0], notebook_id, "local", limit=1)

    assert len(rows) == 1
    assert rows[0]["content"] == "最近的一块"


@pytest.mark.asyncio
async def test_file_scope_filters(sqlite_factory):
    notebook_id, file_id, _ = await _seed(sqlite_factory)
    store = LocalVectorStore(session_factory=sqlite_factory)

    hit = await store.search(
        [1.0, 0.0, 0.0], notebook_id, "local", file_ids=[file_id]
    )
    miss = await store.search(
        [1.0, 0.0, 0.0], notebook_id, "local", file_ids=[str(uuid.uuid4())]
    )

    assert len(hit) == 3
    assert miss == []


@pytest.mark.asyncio
async def test_disabled_file_is_invisible(sqlite_factory):
    notebook_id, _, _ = await _seed(sqlite_factory, enabled=False)
    store = LocalVectorStore(session_factory=sqlite_factory)

    assert await store.search([1.0, 0.0, 0.0], notebook_id, "local") == []


def test_factory_picks_by_dialect():
    from dialect_test_utils import sqlite_dialect

    with sqlite_dialect():
        import storage.vector_store as module

        assert isinstance(module.build_vector_store(), module.LocalVectorStore)

    import storage.vector_store as module

    assert isinstance(module.build_vector_store(), module.PgVectorStore)
