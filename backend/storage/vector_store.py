"""向量检索与试卷读取的存储端口。

把 pgvector 相关 SQL（``<=>``、``CAST``、is_enabled / user_id 过滤）从
``parsers/ingestion.py`` 搬到这里，对外行为不变：SQL 原样、返回字段原样。

两种库各一个实现，调用方只在 ``build_vector_store`` 一处二选一：
- ``PgVectorStore``：线上，排序交给数据库的 ``<=>``；
- ``LocalVectorStore``：本地 SQLite，把候选读出来在 Python 里算余弦。
两个实现的返回字段与 ``score`` 含义一致，上层感觉不到换了实现。
"""

from __future__ import annotations

import json
import uuid
from typing import Any, Protocol

import numpy as np
from sqlalchemy import text

from domain import FILE_CATEGORY_EXAM
from storage import dialect
from storage.database import get_session
from storage.queries import chunk_count_sql


def _uuid_list(file_ids: list[str] | None) -> list[uuid.UUID] | None:
    """把外部传进来的 id 串转成 asyncpg 能编码的 uuid 列表（None 原样透传）。

    SQL 里两处 `CAST(:file_ids AS uuid[])`：一处判空、一处做 ANY。参数必须显式
    带类型，否则 asyncpg 报「无法确定参数的数据类型」（裸 `:file_ids IS NULL`
    就是这么挂的）。
    """
    if file_ids is None:
        return None
    return [uuid.UUID(str(file_id)) for file_id in file_ids]


class VectorStore(Protocol):
    """检索端口：搜索课件切片、列试卷、按展示名读试卷原文。"""

    async def search(
        self,
        query_vector: list[float],
        notebook_id: str,
        user_id: str,
        limit: int = 5,
        file_ids: list[str] | None = None,
    ) -> list[dict]:
        """在指定笔记本内按向量相似度检索（只含启用课件）。

        `file_ids` 给了就只在这些文件里检索（出题时用户勾选的那几份）；
        None 表示不按文件过滤，行为与改造前一致。
        """
        ...

    async def list_exam_files(
        self,
        notebook_id: str,
        user_id: str,
        file_ids: list[str] | None = None,
    ) -> list[dict]:
        """本笔记本里可读取的试卷/作业列表（只列启用的；可按 file_ids 限定）。"""
        ...

    async def read_document(
        self,
        notebook_id: str,
        user_id: str,
        name: str,
        page_start: int | None = None,
        page_end: int | None = None,
    ) -> str:
        """按展示名读取试卷原文；可选页码范围，返回带页标的纯文本。"""
        ...


class PgVectorStore:
    """``VectorStore`` 的 PostgreSQL + pgvector 实现。"""

    def __init__(self, session_factory=get_session):
        self._session = session_factory

    async def search(
        self,
        query_vector: list[float],
        notebook_id: str,
        user_id: str,
        limit: int = 5,
        file_ids: list[str] | None = None,
    ) -> list[dict]:
        """在指定笔记本内做向量检索。

        返回的每一行都带 doc_title（本笔记本内的展示名，没有则回落原始文件名）、
        score（余弦相似度，1 - 距离）、file_id 与 page_number（DOCX 是 NULL），
        直接就是 sources 帧需要的形状——前端靠后两个字段做「原文定位」。

        `file_ids` 的过滤写在 SQL 里而不是查完再筛：LIMIT 在筛之前生效，先取 5 条
        再过滤会把「勾了 A 文件」变成「A 文件里可能一条都不剩」。
        """
        sql = """
            SELECT
                c.content,
                c.page_number,
                c.chunk_index,
                f.id AS file_id,
                COALESCE(nf.display_name, f.original_filename) AS doc_title,
                1 - (c.embedding <=> CAST(:query_vec AS vector)) AS score
            FROM chunks c
            JOIN files f ON f.id = c.file_id
            JOIN notebook_files nf ON nf.file_id = c.file_id
            JOIN notebooks n ON n.id = nf.notebook_id AND n.user_id = :user_id
            WHERE nf.notebook_id = :notebook_id AND nf.is_enabled
              AND f.user_id = :user_id
              AND c.embedding IS NOT NULL
              AND (
                    CAST(:file_ids AS uuid[]) IS NULL
                 OR c.file_id = ANY(CAST(:file_ids AS uuid[]))
              )
            ORDER BY c.embedding <=> CAST(:query_vec AS vector)
            LIMIT :limit
        """

        async with self._session() as session:
            result = await session.execute(
                text(sql),
                {
                    "query_vec": str(query_vector),
                    "notebook_id": uuid.UUID(str(notebook_id)),
                    "user_id": user_id,
                    "limit": limit,
                    "file_ids": _uuid_list(file_ids),
                },
            )
            rows = result.mappings().all()

        return [dict(row) for row in rows]

    async def list_exam_files(
        self,
        notebook_id: str,
        user_id: str,
        file_ids: list[str] | None = None,
    ) -> list[dict]:
        """本笔记本里可用于 read_document 的试卷/作业列表（只列启用的）。

        `file_ids` 与 `search` 同义：None 不过滤，给了就只列这几份。
        """
        sql = f"""
            SELECT f.id AS file_id,
                   COALESCE(nf.display_name, f.original_filename) AS title,
                   f.doc_type,
                   {chunk_count_sql("f.id", alias="segment_count")}
            FROM notebook_files nf
            JOIN notebooks n ON n.id = nf.notebook_id AND n.user_id = :user_id
            JOIN files f ON f.id = nf.file_id
            WHERE nf.notebook_id = :notebook_id
              AND nf.is_enabled
              AND f.user_id = :user_id
              AND f.category = :category
              AND (
                    CAST(:file_ids AS uuid[]) IS NULL
                 OR f.id = ANY(CAST(:file_ids AS uuid[]))
              )
            ORDER BY title
        """
        async with self._session() as session:
            rows = (
                await session.execute(
                    text(sql),
                    {
                        "notebook_id": uuid.UUID(str(notebook_id)),
                        "user_id": user_id,
                        "category": FILE_CATEGORY_EXAM,
                        "file_ids": _uuid_list(file_ids),
                    },
                )
            ).mappings().all()
        return [dict(row) for row in rows]

    async def read_document(
        self,
        notebook_id: str,
        user_id: str,
        name: str,
        page_start: int | None = None,
        page_end: int | None = None,
    ) -> str:
        """按展示名读取试卷原文；可选页码范围。返回带页标的纯文本（有上限）。"""
        sql = f"""
            SELECT c.chunk_index, c.page_number, c.content
            FROM chunks c
            JOIN files f ON f.id = c.file_id
            JOIN notebook_files nf ON nf.file_id = c.file_id
            JOIN notebooks n ON n.id = nf.notebook_id AND n.user_id = :user_id
            WHERE nf.notebook_id = :notebook_id
              AND nf.is_enabled
              AND f.user_id = :user_id
              AND f.category = :category
              AND (
                    {dialect.ilike("COALESCE(nf.display_name, f.original_filename)", ":name")}
                 OR {dialect.ilike("f.original_filename", ":name")}
              )
        """
        params: dict[str, Any] = {
            "notebook_id": uuid.UUID(str(notebook_id)),
            "user_id": user_id,
            "category": FILE_CATEGORY_EXAM,
            "name": f"%{name}%",
        }
        if page_start is not None:
            sql += " AND c.page_number >= :page_start"
            params["page_start"] = page_start
        if page_end is not None:
            sql += " AND c.page_number <= :page_end"
            params["page_end"] = page_end
        sql += " ORDER BY c.chunk_index"

        async with self._session() as session:
            rows = (await session.execute(text(sql), params)).mappings().all()

        if not rows:
            return ""
        parts = []
        for row in rows:
            head = f"（第 {row['page_number']} 页）\n" if row["page_number"] else ""
            parts.append(head + row["content"])
        # 单次读取上限：试卷很长时也不能把整本塞进上下文
        return "\n\n".join(parts)[:12000]


def _as_vector(value: Any) -> list[float] | None:
    """把库里读回来的向量转成 float 列表。

    PG 的 pgvector 列回来可能是 list 或 numpy 数组；SQLite 的 JSON 列回来是文本
    ``'[0.1, 0.2, ...]'``。两种都认，认不出来返回 None（那条块跳过，不让一条坏数据
    把整次检索打掉）。
    """
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    try:
        return [float(x) for x in value]
    except (TypeError, ValueError):
        return None


class LocalVectorStore(PgVectorStore):
    """``VectorStore`` 的本地实现：候选读出来，Python 算余弦。

    与 ``PgVectorStore`` 的差别只在「按相似度排序」这一步：那边交给 SQL 的
    ``ORDER BY embedding <=> :v LIMIT 5``，这里把当前笔记本的候选块连向量一起读出来，
    算完取前 N。按「一本书几千块」的量级估，单用户完全够用。

    另外两个方法（列试卷、按名字读原文）不涉及向量，直接继承。

    ``score`` 口径与 PG 一致：都是余弦相似度（1 表示方向相同，0 表示无关，
    负数表示相反）。浮点末位会与 pgvector 的 float4 略有差异，验收比「取回哪几条」，
    不比分数的小数位。
    """

    async def search(
        self,
        query_vector: list[float],
        notebook_id: str,
        user_id: str,
        limit: int = 5,
        file_ids: list[str] | None = None,
    ) -> list[dict]:
        sql = f"""
            SELECT c.content, c.page_number, c.chunk_index,
                   f.id AS file_id,
                   COALESCE(nf.display_name, f.original_filename) AS doc_title,
                   c.embedding
              FROM chunks c
              JOIN files f ON f.id = c.file_id
              JOIN notebook_files nf ON nf.file_id = c.file_id
              JOIN notebooks n ON n.id = nf.notebook_id AND n.user_id = :user_id
             WHERE nf.notebook_id = :notebook_id
               AND nf.is_enabled
               AND f.user_id = :user_id
               AND c.embedding IS NOT NULL
               AND (
                     :file_ids IS NULL
                  OR {dialect.any_list("c.file_id", ":file_ids", cast="uuid")}
               )
        """
        params: dict[str, Any] = {
            "notebook_id": dialect.uuid_param(notebook_id),
            "user_id": user_id,
            "file_ids": dialect.any_param(file_ids) if file_ids is not None else None,
        }
        async with self._session() as session:
            rows = (await session.execute(text(sql), params)).mappings().all()

        kept: list[dict] = []
        vectors: list[list[float]] = []
        for row in rows:
            vector = _as_vector(row["embedding"])
            if vector is None or len(vector) != len(query_vector):
                continue
            kept.append(row)
            vectors.append(vector)
        if not kept:
            return []

        matrix = np.asarray(vectors, dtype=np.float32)
        query = np.asarray(query_vector, dtype=np.float32)
        query_norm = float(np.linalg.norm(query))
        if query_norm == 0.0:
            return []
        norms = np.linalg.norm(matrix, axis=1)
        norms[norms == 0.0] = 1e-12
        scores = (matrix @ query) / (norms * query_norm)

        top = np.argsort(-scores, kind="stable")[: max(1, int(limit))]
        return [
            {
                "content": kept[index]["content"],
                "page_number": kept[index]["page_number"],
                "chunk_index": kept[index]["chunk_index"],
                "file_id": dialect.uuid_text(kept[index]["file_id"]),
                "doc_title": kept[index]["doc_title"],
                "score": float(scores[index]),
            }
            for index in top
        ]


def build_vector_store(session_factory=get_session) -> VectorStore:
    """按当前数据库选实现。**全仓唯一**的向量实现选择点。"""
    if dialect.current_dialect() == dialect.SQLITE:
        return LocalVectorStore(session_factory)
    return PgVectorStore(session_factory)
