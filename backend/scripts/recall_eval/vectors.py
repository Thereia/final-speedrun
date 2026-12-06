
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

CACHE_PATH = Path(__file__).resolve().parents[2] / "data" / "eval_query_vectors.json"
MODEL_TAG = "embedding-3/2048"
PRECISION = 5
EMBED_BUDGET_S = 30.0


class QueryVectorCache:
    def __init__(self, path: Path = CACHE_PATH) -> None:
        self.path = path
        self.vectors: dict[str, list[float]] = {}
        self.hits = 0
        self.misses = 0
        if path.exists():
            try:
                raw = json.loads(path.read_text("utf-8"))
            except ValueError:
                raw = {}
            if raw.get("model") == MODEL_TAG:
                self.vectors = raw.get("vectors") or {}
            else:
                print(f"[cache] {path.name} 的 model 标记不匹配，丢弃重建")

    def get(self, query: str) -> list[float] | None:
        vector = self.vectors.get(query)
        if vector is None:
            self.misses += 1
        else:
            self.hits += 1
        return vector

    def put(self, query: str, vector: list[float]) -> None:
        self.vectors[query] = [round(float(x), PRECISION) for x in vector]

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps({"model": MODEL_TAG, "vectors": self.vectors}, ensure_ascii=False),
            encoding="utf-8",
        )

    def report(self) -> str:
        total = self.hits + self.misses
        rate = (self.hits / total * 100) if total else 0.0
        return f"向量缓存：命中 {self.hits} / 共 {total}（{rate:.0f}%），已存 {len(self.vectors)} 条"


async def search_with_cache(
    service,
    cache: QueryVectorCache,
    *,
    query: str,
    notebook_id: str,
    user_id: str,
    limit: int,
    file_ids: list[str] | None = None,
) -> list[dict]:
    vector = cache.get(query)
    if vector is None:
        vector = await asyncio.to_thread(
            service.embedding_service.embed_text,
            query,
            deadline_at=time.monotonic() + EMBED_BUDGET_S,
        )
        cache.put(query, vector)
    return await service.vector_store.search(
        vector,
        notebook_id=notebook_id,
        user_id=user_id,
        limit=limit,
        file_ids=file_ids,
    )
