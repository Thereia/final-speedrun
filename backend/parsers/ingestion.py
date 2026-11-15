from parsers.pdf_parser import PDFParser
from parsers.docx_parser import DocxParser
from parsers.embedding import EmbeddingService
from parsers.base import ParsedDocument
from storage.database import get_session
from storage.models import Document, DocumentChunk
from pathlib import Path
from typing import Optional
import uuid
import structlog

logger = structlog.get_logger()


class DocumentIngestionService:
    """文档入库服务：解析 → Embedding → 写入 PostgreSQL"""

    def __init__(self):
        self.embedding_service = EmbeddingService()
        self._parsers = {
            "pdf": PDFParser(),
            "docx": DocxParser(),
        }

    def _get_parser(self, file_path: str):
        suffix = Path(file_path).suffix.lower().lstrip(".")
        parser = self._parsers.get(suffix)
        if not parser:
            raise ValueError(f"Unsupported file type: {suffix}")
        return parser

    async def ingest(
        self,
        file_path: str,
        user_id: str,
        category: str = "课件",
        extra_metadata: Optional[dict] = None,
    ) -> str:
        """
        完整入库流程：
        1. 解析文档
        2. 批量生成 Embedding
        3. 写入 documents + document_chunks 表
        返回 document_id
        """
        # 1. 解析文档
        parser = self._get_parser(file_path)
        parsed: ParsedDocument = parser.parse(file_path)

        # 2. 批量生成 Embedding
        texts = [chunk.content for chunk in parsed.chunks]
        embeddings = self.embedding_service.embed_batch(texts)

        # 3. 写入数据库
        document_id = uuid.uuid4()
        async with get_session() as session:
            # 写文档记录
            doc = Document(
                id=document_id,
                user_id=user_id,
                title=parsed.title,
                doc_type=parsed.doc_type,
                file_path=file_path,
                category=category,
                extra={**(parsed.metadata), **(extra_metadata or {})},
            )
            session.add(doc)

            # 批量写切片记录
            for chunk, embedding in zip(parsed.chunks, embeddings):
                chunk_record = DocumentChunk(
                    id=uuid.uuid4(),
                    document_id=document_id,
                    user_id=user_id,
                    content=chunk.content,
                    embedding=embedding,
                    chunk_index=chunk.chunk_index,
                    page_number=chunk.page_number,
                    extra=chunk.metadata,
                )
                session.add(chunk_record)

        logger.info(
            "document_ingested",
            document_id=str(document_id),
            user_id=user_id,
            title=parsed.title,
            chunks=parsed.total_chunks,
        )

        return str(document_id)

    async def search(
        self,
        query: str,
        user_id: str,
        limit: int = 5,
    ) -> list[dict]:
        """
        向量语义检索：
        1. query → Embedding
        2. pgvector cosine similarity 检索
        """
        query_vector = self.embedding_service.embed_text(query)

        async with get_session() as session:
            # pgvector cosine distance（<=> 操作符，越小越相似）
            result = await session.execute(
                """
                SELECT
                    dc.content,
                    dc.page_number,
                    dc.chunk_index,
                    d.title   AS doc_title,
                    d.category,
                    1 - (dc.embedding <=> :query_vec::vector) AS score
                FROM document_chunks dc
                JOIN documents d ON d.id = dc.document_id
                WHERE dc.user_id = :user_id
                ORDER BY dc.embedding <=> :query_vec::vector
                LIMIT :limit
                """,
                {
                    "query_vec": str(query_vector),
                    "user_id": user_id,
                    "limit": limit,
                },
            )
            rows = result.mappings().all()

        return [dict(row) for row in rows]
