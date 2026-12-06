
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

    async def search(
        self,
        query_vector: list[float],
        notebook_id: str,
        user_id: str,
        limit: int = 5,
        file_ids: list[str] | None = None,
        query_text: str | None = None,
    ) -> list[dict]:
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
    return {
        "content": row["content"],
        "page_number": row["page_number"],
        "chunk_index": row["chunk_index"],
        "file_id": dialect.uuid_text(row["file_id"]),
        "doc_title": row["doc_title"],
        "score": score,
    }
