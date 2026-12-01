"""PostgreSQL + pgvector：排序交给数据库的 ``<=>``。

这是线上那条路径，SQL 与改造前逐字相同（只把参数换成 ``dialect`` 的规范化函数）。
"""

from __future__ import annotations

import uuid

from sqlalchemy import text

from storage import dialect
from storage.vector_store.common import SqlVectorStore


class PgVectorStore(SqlVectorStore):
    """``VectorStore`` 的 PostgreSQL + pgvector 实现。"""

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
                    "notebook_id": dialect.uuid_param(notebook_id),
                    "user_id": user_id,
                    "limit": limit,
                    "file_ids": (
                        None
                        if file_ids is None
                        else [uuid.UUID(str(file_id)) for file_id in file_ids]
                    ),
                },
            )
            rows = result.mappings().all()

        return [dict(row) for row in rows]
