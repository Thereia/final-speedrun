"""智谱 embedding-3 向量生成。

对外只有两个同步方法（`embed_text` / `embed_batch`）。它们**都是同步的**：SDK 本身
就是阻塞 I/O，异步入口负责 `asyncio.to_thread` 包一层（见 parsers/ingestion.py），
业务层不必关心线程。

每一次调用都走 `llm.policy.call_with_policy`：429/5xx/超时会重试，4xx 直接失败，
重试用尽或不可重试都变成可读的 503，而不是把智谱的异常族扔给业务层。
"""

import time
from typing import List

import httpx
import structlog

from config import create_zhipu_client
from llm.policy import call_with_policy, observe_span

logger = structlog.get_logger()

# 模型名只在这一处：单条与批量必须同一个模型，否则两边的向量空间对不上
EMBED_MODEL = "embedding-3"

# 向量接口单独的超时：连接 8s、读写 30s。
# 为什么不跟着 SDK 默认的 300s 走：embedding 是同步调用，跑在 asyncio 的默认线程池
# （min(32, cpu+4) 个线程）里，一条 300s 的慢请求会长期占住一个线程，把别处的
# to_thread 一起拖住。短超时 + deadline 比「给 embedding 单开一个线程池」便宜。
EMBED_TIMEOUT = httpx.Timeout(30.0, connect=8.0)

# 一次 embedding 调用的预算（秒）：与上面的读写超时同一个数量级，意思是一批
# 「含重试」一共只给这么多。不是整条任务的预算——那属于任务编排（R2），
# 到时候从这里灌进来。
EMBED_BUDGET_S = 30.0


class EmbeddingService:
    """智谱 embedding-3 向量生成服务"""

    # 智谱 embedding-3 维度
    DIMENSION = 2048
    # 单次批量上限（避免超过 API 限制）
    BATCH_SIZE = 25

    def __init__(self):
        # 单独一个客户端：超时比问答用的短（见 EMBED_TIMEOUT）
        self.client = create_zhipu_client(timeout=EMBED_TIMEOUT)

    def embed_text(self, text: str) -> List[float]:
        """单条文本生成向量。

        检索链路走这里（`FileIngestionService.search`），所以它和批量一样必须
        有重试与分类：只包批量等于在检索上留了个洞。
        """
        response = call_with_policy(
            self.client.embeddings.create,
            model=EMBED_MODEL,
            input=text,
            stage="embedding",
            deadline_at=time.monotonic() + EMBED_BUDGET_S,
            validate=_expect_at_least_one,
        )
        return response.data[0].embedding

    def embed_batch(self, texts: List[str]) -> List[List[float]]:
        """批量生成向量（自动分批）。

        每批一次调用、一次重试预算；整批共用一个 deadline（`EMBED_BUDGET_S * 批数`），
        免得一批卡住就把后面所有批次的预算吃光。

        整批的耗时另发一条 span 记录：policy 只看得到「一批」，「120s 够不够」
        问的是整批（docs/spec-r15-unified-model-calls.md §4 末段）。
        """
        all_embeddings: List[List[float]] = []
        batches = [
            texts[i: i + self.BATCH_SIZE]
            for i in range(0, len(texts), self.BATCH_SIZE)
        ]
        deadline_at = time.monotonic() + EMBED_BUDGET_S * max(len(batches), 1)
        started_at = time.monotonic()

        for batch_index, batch in enumerate(batches):
            response = call_with_policy(
                self.client.embeddings.create,
                model=EMBED_MODEL,
                input=batch,
                stage="embedding",
                deadline_at=deadline_at,
                validate=_expect_same_count(len(batch)),
            )
            # API 返回的 data 列表按 index 排序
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
    """单条调用至少要回一条向量。

    回空不是「没有结果」，是上游没干活。不挡的话 `data[0]` 会抛 IndexError，
    在业务层看来就是一个 500 的裸异常。
    """
    got = len(response.data)
    if got < 1:
        raise ValueError(f"embedding 返回 {got} 条向量，期望至少 1 条")


def _expect_same_count(expected: int):
    """批量调用必须一条进一条出。

    少返一条就是「静默丢尾块」的源头：改前 `zip(chunks, embeddings)` 会悄悄截断，
    文件照入库、`chunk_count` 还是全量，用户以为进去了、检索却永远差最后几页。
    """

    def _check(response) -> None:
        got = len(response.data)
        if got != expected:
            raise ValueError(f"embedding 返回 {got} 条向量，期望 {expected} 条")

    return _check
