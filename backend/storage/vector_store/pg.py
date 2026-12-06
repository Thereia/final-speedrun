"""PostgreSQL + pgvector：向量排序交给数据库的 ``<=>``，关键词腿在 Python 侧补一路。

向量那一段 SQL 与改造前逐字相同（只把 LIMIT 换成候选深度）。关键词腿需要全量正文，
在数据库侧只能再查一次——SQLite 那份（`local.py`）已经把行读进内存了，没这问题。

**为什么不把关键词腿也写成 SQL**：PG 的中文全文检索要装 `zhparser` 扩展，线上库不一定
有；而 SQLite 的 FTS5 中文要用 trigram tokenizer。两边各写一套等于把「双方言」这件事
从 9 个片段扩散到一整个检索功能。内存 BM25 一份代码两端都能跑，代价是每次查询多读一遍
正文（966 块约 200KB）。
"""

from __future__ import annotations

import uuid

from sqlalchemy import text

from storage import dialect
from storage.vector_store.bm25 import CANDIDATE_DEPTH, Bm25Index, rrf_fuse
from storage.vector_store.common import SqlVectorStore

_COLUMNS = """
    c.id AS chunk_id,
    c.content,
    c.page_number,
    c.chunk_index,
    f.id AS file_id,
    COALESCE(nf.display_name, f.original_filename) AS doc_title
"""

_FROM = """
    FROM chunks c
    JOIN files f ON f.id = c.file_id
    JOIN notebook_files nf ON nf.file_id = c.file_id
    JOIN notebooks n ON n.id = nf.notebook_id AND n.user_id = :user_id
    WHERE nf.notebook_id = :notebook_id AND nf.is_enabled
      AND f.user_id = :user_id
      AND (
            CAST(:file_ids AS uuid[]) IS NULL
         OR c.file_id = ANY(CAST(:file_ids AS uuid[]))
      )
"""


class PgVectorStore(SqlVectorStore):
    """``VectorStore`` 的 PostgreSQL + pgvector 实现。"""

    async def search(
        self,
        query_vector: list[float],
        notebook_id: str,
        user_id: str,
        limit: int = 5,
        file_ids: list[str] | None = None,
        query_text: str | None = None,
    ) -> list[dict]:
        """在指定笔记本内检索。

        返回的每一行都带 doc_title、score（余弦相似度，1 - 距离）、file_id 与
        page_number（DOCX 是 NULL），直接就是 sources 帧需要的形状。

        `query_text` 非空时多跑一条关键词腿并做 RRF 融合：顺序由融合决定，
        `score` 仍然是余弦——前端那个百分比标的是「相似度」，换成别的量纲会撒谎。

        `file_ids` 的过滤写在 SQL 里而不是查完再筛：LIMIT 在筛之前生效，先取 5 条
        再过滤会把「勾了 A 文件」变成「A 文件里可能一条都不剩」。
        """
        depth = max(int(limit), CANDIDATE_DEPTH) if query_text else max(1, int(limit))
        params = {
            "query_vec": str(query_vector),
            "notebook_id": dialect.uuid_param(notebook_id),
            "user_id": user_id,
            "file_ids": _file_ids(file_ids),
        }

        async with self._session() as session:
            rows = (
                await session.execute(
                    text(
                        f"""
                        SELECT {_COLUMNS},
                               1 - (c.embedding <=> CAST(:query_vec AS vector)) AS score
                        {_FROM}
                          AND c.embedding IS NOT NULL
                        ORDER BY c.embedding <=> CAST(:query_vec AS vector)
                        LIMIT :depth
                        """
                    ),
                    {**params, "depth": depth},
                )
            ).mappings().all()

            if not query_text or not rows:
                return [_row(row, float(row["score"])) for row in rows[: max(1, int(limit))]]

            texts = (
                await session.execute(text(f"SELECT {_COLUMNS} {_FROM}"), params)
            ).mappings().all()

        by_id = {str(row["chunk_id"]): row for row in texts}
        for row in rows:
            by_id.setdefault(str(row["chunk_id"]), row)

        index = Bm25Index([row["content"] or "" for row in texts])
        keyword_order = [str(texts[position]["chunk_id"]) for position, _ in index.search(query_text, depth)]
        vector_order = [str(row["chunk_id"]) for row in rows]
        if not keyword_order:
            # 关键词一路零命中：只按向量走，不清空。融合只决定顺序，不决定谁在不在。
            return [_row(row, float(row["score"])) for row in rows[: max(1, int(limit))]]

        chosen = rrf_fuse([vector_order, keyword_order])[: max(1, int(limit))]

        missing = [cid for cid in chosen if cid not in {str(r["chunk_id"]) for r in rows}]
        cosine = {str(row["chunk_id"]): float(row["score"]) for row in rows}
        if missing:
            cosine.update(await self._cosines(query_vector, missing))

        return [
            _row(by_id[cid], cosine.get(cid, 0.0)) for cid in chosen if cid in by_id
        ]

    async def _cosines(self, query_vector: list[float], chunk_ids: list[str]) -> dict[str, float]:
        """关键词腿带进来的行没有余弦，补一次小查询（最多 `limit` 条）。"""
        async with self._session() as session:
            rows = (
                await session.execute(
                    text(
                        """
                        SELECT c.id AS chunk_id,
                               1 - (c.embedding <=> CAST(:query_vec AS vector)) AS score
                        FROM chunks c
                        WHERE c.id = ANY(CAST(:ids AS uuid[]))
                          AND c.embedding IS NOT NULL
                        """
                    ),
                    {
                        "query_vec": str(query_vector),
                        "ids": [uuid.UUID(cid) for cid in chunk_ids],
                    },
                )
            ).mappings().all()
        return {str(row["chunk_id"]): float(row["score"]) for row in rows}


def _file_ids(file_ids: list[str] | None):
    if file_ids is None:
        return None
    return [uuid.UUID(str(file_id)) for file_id in file_ids]


def _row(row, score: float) -> dict:
    """对外形状与本地实现逐字段一致。"""
    return {
        "content": row["content"],
        "page_number": row["page_number"],
        "chunk_index": row["chunk_index"],
        "file_id": dialect.uuid_text(row["file_id"]),
        "doc_title": row["doc_title"],
        "score": score,
    }
