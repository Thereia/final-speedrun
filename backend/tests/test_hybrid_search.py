"""关键词腿与融合的契约。

守三件事：
1. 分词规则（中文二元组 + 英文词）不会悄悄退化成整串匹配；
2. 融合**只改顺序**：两路都没命中时结果与纯向量逐条相同，绝不清空；
3. `score` 永远是余弦相似度，不是融合分数——前端那个百分比标的是「相似度」。
"""

from __future__ import annotations

import math
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from storage.models import Base, Chunk, DocumentFile, Notebook, NotebookFile
from storage.vector_store.bm25 import Bm25Index, rrf_fuse, tokenize


def _unit(x: float, y: float):  # 二维单位向量，方便手算余弦
    norm = math.hypot(x, y)
    return [x / norm, y / norm]


def test_tokenize_splits_chinese_into_bigrams_and_latin_into_words():
    assert tokenize("有界缓冲区") == ["有界", "界缓", "缓冲", "冲区"]
    assert tokenize("CPU Scheduling") == ["cpu", "scheduling"]
    # 单字中文单独成词，不然「锁」这种一个字的查询会零命中
    assert tokenize("锁") == ["锁"]


def test_bm25_ranks_literal_overlap_first():
    index = Bm25Index(
        [
            "6.38 Bounded-Buffer Problem semaphore full empty mutex",
            "correct operation",
            "死锁的四个必要条件：互斥、占有并等待、非抢占、循环等待",
        ]
    )
    ranked = index.search("死锁的四个必要条件", limit=3)
    assert ranked, "中文查询必须有命中"
    assert ranked[0][0] == 2
    # 零字面重合的文档不该出现在关键词结果里（它仍然活在向量那一路）
    assert [position for position, _ in ranked] == [2]


def test_rrf_prefers_the_item_both_legs_like():
    fused = rrf_fuse([["a", "b", "c"], ["c", "b", "a"]])
    assert fused[0] == "a"  # 两路都是第一/第三，总分并列时按 key 稳定排序
    assert set(fused) == {"a", "b", "c"}
    # 只在一路里出现的也能被带进来
    assert rrf_fuse([["a"], ["b"]])[0] in {"a", "b"}


@pytest_asyncio.fixture
async def sqlite_factory():
    from dialect_test_utils import sqlite_dialect

    with sqlite_dialect():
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

        try:
            yield factory
        finally:
            await engine.dispose()


async def _seed(factory):
    """造出真实故障的形状：向量最像的那块字面毫不相干。"""
    notebook_id = uuid.uuid4()
    file_id = uuid.uuid4()
    async with factory() as session:
        session.add(Notebook(id=notebook_id, user_id="local", title="笔记本", is_pinned=False))
        session.add(
            DocumentFile(
                id=file_id,
                user_id="local",
                sha256="0" * 64,
                original_filename="讲义.pdf",
                doc_type="pdf",
                category="material",
                file_path="/tmp/讲义.pdf",
                size=1,
            )
        )
        await session.flush()
        session.add(
            NotebookFile(
                id=uuid.uuid4(), notebook_id=notebook_id, file_id=file_id, is_enabled=True
            )
        )
        await session.flush()
        # ① 与查询向量完全相同，但正文是碎片 —— 纯向量的第一名
        # ② 余弦 0.6，但正文命中了查询词 —— 关键词的第一名
        # ③ 余弦 0，正文也无关
        for index, (content, vector) in enumerate(
            [
                ("correct operation", [1.0, 0.0]),
                ("死锁的四个必要条件：互斥、占有并等待、非抢占、循环等待", _unit(0.6, 0.8)),
                ("8.3.2 数值表示法", [0.0, 1.0]),
            ]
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
    return str(notebook_id)


@pytest.mark.asyncio
async def test_vector_only_keeps_the_fragment_on_top(sqlite_factory):
    """不带 query_text 时行为不变：碎片仍然排第一（这是要被修掉的那个现状）。"""
    from storage.vector_store import LocalVectorStore

    notebook_id = await _seed(sqlite_factory)
    rows = await LocalVectorStore(session_factory=sqlite_factory).search(
        [1.0, 0.0], notebook_id, "local", limit=2
    )
    assert rows[0]["content"] == "correct operation"


@pytest.mark.asyncio
async def test_keyword_leg_demotes_the_fragment(sqlite_factory):
    from storage.vector_store import LocalVectorStore

    notebook_id = await _seed(sqlite_factory)
    rows = await LocalVectorStore(session_factory=sqlite_factory).search(
        [1.0, 0.0], notebook_id, "local", limit=2, query_text="死锁的四个必要条件"
    )
    assert rows[0]["content"].startswith("死锁的四个必要条件")
    # score 仍然是余弦，不是融合分数：它标的是「相似度」
    assert rows[0]["score"] == pytest.approx(0.6, abs=1e-5)
    assert rows[1]["score"] == pytest.approx(1.0, abs=1e-5)


@pytest.mark.asyncio
async def test_no_keyword_hit_falls_back_to_vector_order(sqlite_factory):
    """关键词一路零命中时，结果与纯向量逐条相同 —— 融合不能把结果清空。"""
    from storage.vector_store import LocalVectorStore

    notebook_id = await _seed(sqlite_factory)
    store = LocalVectorStore(session_factory=sqlite_factory)
    plain = await store.search([1.0, 0.0], notebook_id, "local", limit=3)
    hybrid = await store.search(
        [1.0, 0.0], notebook_id, "local", limit=3, query_text="zzzz 不存在的东西"
    )
    assert [row["content"] for row in hybrid] == [row["content"] for row in plain]


@pytest.mark.asyncio
async def test_hybrid_keeps_the_result_shape(sqlite_factory):
    """对外字段不变：`chunk_id` 只用于融合，不许漏出去。"""
    from storage.vector_store import LocalVectorStore

    notebook_id = await _seed(sqlite_factory)
    rows = await LocalVectorStore(session_factory=sqlite_factory).search(
        [1.0, 0.0], notebook_id, "local", limit=1, query_text="死锁"
    )
    assert set(rows[0]) == {
        "content",
        "page_number",
        "chunk_index",
        "file_id",
        "doc_title",
        "score",
    }
