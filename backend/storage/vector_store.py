"""向量检索与试卷读取的存储端口。

把 pgvector 相关 SQL（``<=>``、``CAST``、is_enabled / user_id 过滤）从
``parsers/ingestion.py`` 搬到这里，对外行为不变：SQL 原样、返回字段原样。

这样「以后本地部署换一个向量实现」只需要换 ``VectorStore`` 的实现类；
``FileIngestionService`` 只保留 embedding 与入库。
"""

from __future__ import annotations

import uuid
from typing import Any, Protocol

from sqlalchemy import text

from domain import FILE_CATEGORY_EXAM
from storage.database import get_session
from storage.queries import chunk_count_sql


class VectorStore(Protocol):
    """检索端口：搜索课件切片、列试卷、按展示名读试卷原文。"""

    async def search(
        self,
        query_vector: list[float],
        notebook_id: str,
        user_id: str,
        limit: int = 5,
    ) -> list[dict]:
        """在指定笔记本内按向量相似度检索（只含启用课件）。"""
        ...

    async def list_exam_files(self, notebook_id: str, user_id: str) -> list[dict]:
        """本笔记本里可读取的试卷/作业列表（只列启用的）。"""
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
    ) -> list[dict]:
        """在指定笔记本内做向量检索。

        返回的每一行都带 doc_title（本笔记本内的展示名，没有则回落原始文件名）、
        score（余弦相似度，1 - 距离）、file_id 与 page_number（DOCX 是 NULL），
        直接就是 sources 帧需要的形状——前端靠后两个字段做「原文定位」。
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
                },
            )
            rows = result.mappings().all()

        return [dict(row) for row in rows]

    async def list_exam_files(self, notebook_id: str, user_id: str) -> list[dict]:
        """本笔记本里可用于 read_document 的试卷/作业列表（只列启用的）。"""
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
        sql = """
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
                    COALESCE(nf.display_name, f.original_filename) ILIKE :name
                 OR f.original_filename ILIKE :name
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
