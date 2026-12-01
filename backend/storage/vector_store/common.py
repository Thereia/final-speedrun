"""两种检索实现共用的部分：按展示名列试卷、按名字读原文。

这两个方法不涉及向量排序，两种库的 SQL 完全一样（靠 ``storage.dialect`` 的片段抹平
差别），所以只写一份，由 ``pg.py`` / ``local.py`` 继承。

事务边界仍由调用方掌握：这里只收 ``session_factory``，每个方法自己开一个会话，
与改造前一致。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import text

from domain import FILE_CATEGORY_EXAM
from storage import dialect
from storage.database import get_session
from storage.queries import chunk_count_sql


class SqlVectorStore:
    """公共基类：试卷名单与原文读取。"""

    def __init__(self, session_factory=get_session):
        self._session = session_factory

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
        """
        params: dict[str, Any] = {
            "notebook_id": dialect.uuid_param(notebook_id),
            "user_id": user_id,
            "category": FILE_CATEGORY_EXAM,
        }
        # 按需拼这一句：`CAST(:file_ids AS uuid[]) IS NULL` 在 SQLite 上没有对应写法，
        # 而裸的 `:file_ids IS NULL` 会让 asyncpg 推断不出参数类型。
        if file_ids is not None:
            sql += f" AND {dialect.any_list('f.id', ':file_ids', cast='uuid')}"
            params["file_ids"] = _id_list(file_ids)
        sql += " ORDER BY title"

        async with self._session() as session:
            rows = (
                await session.execute(text(sql), params)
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
            "notebook_id": dialect.uuid_param(notebook_id),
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


def _id_list(file_ids: list[str] | None):
    """``file_ids`` 的参数形态：None 原样（SQL 里判空），否则按方言转换。"""
    if file_ids is None:
        return None
    return dialect.any_param([uuid.UUID(str(file_id)) for file_id in file_ids])
