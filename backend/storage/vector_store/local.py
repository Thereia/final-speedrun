"""SQLite：把候选读出来，用 numpy 算余弦。

SQLite 没有向量类型和 ``<=>``。做法是把当前笔记本的候选块连向量一起读出来，
在 Python 里算相似度取前 N。按「一本书几千块」的量级估，单用户完全够用。

``score`` 口径与 ``pg.py`` 一致：都是余弦相似度（1 表示方向相同，0 表示无关）。
浮点末位会与 pgvector 的 float4 略有差异，验收比「取回哪几条」，不比小数位。
"""

from __future__ import annotations

import json
from typing import Any

import numpy as np
from sqlalchemy import text

from storage import dialect
from storage.vector_store.common import SqlVectorStore


def _as_vector(value: Any) -> list[float] | None:
    """把库里读回来的向量转成 float 列表。

    SQLite 的 JSON 列回来是文本 ``'[0.1, 0.2, ...]'``；也兼容已经是 list 的情况。
    认不出来返回 None（那条块跳过，不让一条坏数据把整次检索打掉）。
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


class LocalVectorStore(SqlVectorStore):
    """``VectorStore`` 的本地实现：候选读出来，Python 算余弦。"""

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
