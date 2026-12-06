"""SQLite 本地实现：候选读出来，Python 算余弦；关键词腿也在同一批行上算。

两路做在同一处不是偷懒：这一路已经把整个笔记本的块读进内存了，BM25 的倒排顺手就能建，
再单独查一次库纯属浪费。线上那条（`pg.py`）没有这份特权，所以它多一次查询。

`query_text` 为 None 时行为与改造前逐字一致（纯向量），这样老调用方与既有用例不受影响。
"""

from __future__ import annotations

import json
from typing import Any

import numpy as np
from sqlalchemy import text

from storage import dialect
from storage.vector_store.bm25 import CANDIDATE_DEPTH, Bm25Index, rrf_fuse
from storage.vector_store.common import SqlVectorStore


def _as_vector(value: Any) -> list[float] | None:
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


class LocalVectorStore(SqlVectorStore):
    """``VectorStore`` 的本地实现：候选读出来，Python 算余弦。"""

    async def search(
        self,
        query_vector: list[float],
        notebook_id: str,
        user_id: str,
        limit: int = 5,
        file_ids: list[str] | None = None,
        query_text: str | None = None,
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

        order = _fuse(scores, kept, query_text, limit)
        return [_row(kept[index], float(scores[index])) for index in order]


def _fuse(
    scores: np.ndarray, kept: list[dict], query_text: str | None, limit: int
) -> list[int]:
    """返回最终要返回的行下标（已按融合后的顺序排好）。

    `query_text` 为空时就是改造前的「按余弦取前 limit」。
    """
    depth = max(int(limit), CANDIDATE_DEPTH)
    vector_order = list(np.argsort(-scores, kind="stable")[:depth])
    if not query_text:
        return vector_order[: max(1, int(limit))]

    index = Bm25Index([row["content"] or "" for row in kept])
    keyword_order = [position for position, _ in index.search(query_text, depth)]
    if not keyword_order:
        # 关键词一路一个都没命中（纯符号查询、纯英文查中文等等）：只按向量走，
        # 绝不清空——融合只决定顺序，不决定谁在不在。
        return vector_order[: max(1, int(limit))]

    fused = rrf_fuse(
        [
            [int(position) for position in vector_order],
            keyword_order,
        ]
    )
    return [int(position) for position in fused[: max(1, int(limit))]]


def _row(row: dict, score: float) -> dict:
    """对外形状与改造前一致：六个字段，不多不少。

    融合用的是**行下标**，不是 `chunk_index`——后者在部分 PDF 里是按页重排的
    （同一份文件里出现几十行 `chunk_index=0`），拿它当身份会把不同的块认成同一块。
    """
    return {
        "content": row["content"],
        "page_number": row["page_number"],
        "chunk_index": row["chunk_index"],
        "file_id": dialect.uuid_text(row["file_id"]),
        "doc_title": row["doc_title"],
        "score": score,
    }
