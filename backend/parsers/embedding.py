from config import create_zhipu_client
from typing import List
import structlog

logger = structlog.get_logger()


class EmbeddingService:
    """智谱 embedding-3 向量生成服务"""

    # 智谱 embedding-3 维度
    DIMENSION = 2048
    # 单次批量上限（避免超过 API 限制）
    BATCH_SIZE = 25

    def __init__(self):
        self.client = create_zhipu_client()

    def embed_text(self, text: str) -> List[float]:
        """单条文本生成向量"""
        response = self.client.embeddings.create(
            model="embedding-3",
            input=text,
        )
        return response.data[0].embedding

    def embed_batch(self, texts: List[str]) -> List[List[float]]:
        """批量生成向量（自动分批）"""
        all_embeddings = []

        for i in range(0, len(texts), self.BATCH_SIZE):
            batch = texts[i: i + self.BATCH_SIZE]
            response = self.client.embeddings.create(
                model="embedding-3",
                input=batch,
            )
            # API 返回的 data 列表按 index 排序
            batch_embeddings = [item.embedding for item in sorted(response.data, key=lambda x: x.index)]
            all_embeddings.extend(batch_embeddings)

            logger.info(
                "embedding_batch_done",
                batch_start=i,
                batch_size=len(batch),
                total=len(texts),
            )

        return all_embeddings
