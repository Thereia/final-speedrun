
import time
from typing import List

import httpx
import structlog

from config import create_zhipu_client
from infra.llm.policy import call_with_policy, observe_span

logger = structlog.get_logger()

EMBED_MODEL = "embedding-3"

EMBED_TIMEOUT = httpx.Timeout(30.0, connect=8.0)


class EmbeddingService:

    DIMENSION = 2048
    BATCH_SIZE = 25

    def __init__(self):
        self.client = create_zhipu_client(timeout=EMBED_TIMEOUT)

    def embed_text(self, text: str, *, deadline_at: float) -> List[float]:

        def attempt():
            return self.client.embeddings.create(
                model=EMBED_MODEL,
                input=text,
                timeout=max(1.0, deadline_at - time.monotonic()),
            )

        response = call_with_policy(
            attempt,
            stage="embedding",
            deadline_at=deadline_at,
            validate=_expect_at_least_one,
        )
        return response.data[0].embedding

    def embed_batch(self, texts: List[str], *, deadline_at: float) -> List[List[float]]:
        all_embeddings: List[List[float]] = []
        batches = [
            texts[i: i + self.BATCH_SIZE]
            for i in range(0, len(texts), self.BATCH_SIZE)
        ]
        started_at = time.monotonic()

        for batch_index, batch in enumerate(batches):

            def attempt(batch=batch):
                return self.client.embeddings.create(
                    model=EMBED_MODEL,
                    input=batch,
                    timeout=max(1.0, deadline_at - time.monotonic()),
                )

            response = call_with_policy(
                attempt,
                stage="embedding",
                deadline_at=deadline_at,
                validate=_expect_same_count(len(batch)),
            )
            batch_embeddings = [
                item.embedding for item in sorted(response.data, key=lambda x: x.index)
            ]
            all_embeddings.extend(batch_embeddings)

            logger.info(
                "embedding_batch_done",
                batch_start=batch_index * self.BATCH_SIZE,
                batch_size=len(batch),
                total=len(texts),
            )

        observe_span(
            stage="embedding",
            started_at=started_at,
            outcome="ok",
            attempts=len(batches),
            deadline_at=deadline_at,
        )
        return all_embeddings


def _expect_at_least_one(response) -> None:
    got = len(response.data)
    if got < 1:
        raise ValueError(f"embedding 返回 {got} 条向量，期望至少 1 条")


def _expect_same_count(expected: int):

    def _check(response) -> None:
        got = len(response.data)
        if got != expected:
            raise ValueError(f"embedding 返回 {got} 条向量，期望 {expected} 条")

    return _check
