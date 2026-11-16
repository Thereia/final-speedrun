from parsers.pdf_parser import PDFParser
from parsers.docx_parser import DocxParser
from parsers.embedding import EmbeddingService
from parsers.base import ParsedDocument
from storage.database import get_session
from storage.models import Document, DocumentChunk
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from sqlalchemy import text
import uuid
import structlog

logger = structlog.get_logger()


@dataclass(frozen=True)
class IngestResult:
    """入库结果。

    单独返回切片数与标题，避免调用方为了填一个响应字段再去查一次库，
    也避免像之前那样把 chunks 硬编码成 0。
    """

    document_id: str
    title: str
    chunk_count: int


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
        title: Optional[str] = None,
    ) -> IngestResult:
        """
        完整入库流程：
        1. 解析文档
        2. 批量生成 Embedding
        3. 写入 documents + document_chunks 表
        返回 IngestResult（document_id / 标题 / 实际切片数）

        Args:
            title: 展示用标题。文件落盘时用的是 UUID 文件名，解析器只能取到
                UUID 作为标题，所以调用方应显式传入原始文件名。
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
            doc_title = title or parsed.title
            doc = Document(
                id=document_id,
                user_id=user_id,
                title=doc_title,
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

        return IngestResult(
            document_id=str(document_id),
            title=doc_title,
            chunk_count=parsed.total_chunks,
        )

    async def list_documents(
        self,
        user_id: str,
        category: Optional[str] = None,
    ) -> list[dict]:
        """
        列出用户的文档（含切片数），按创建时间倒序。

        Args:
            user_id: 用户 ID
            category: 文档类别（课件/试卷/作业），不传则返回全部
        """
        sql = """
            SELECT
                d.id          AS document_id,
                d.title,
                d.category,
                d.doc_type,
                COUNT(dc.id)  AS chunk_count,
                d.created_at
            FROM documents d
            LEFT JOIN document_chunks dc ON dc.document_id = d.id
            WHERE d.user_id = :user_id
        """
        params: dict = {"user_id": user_id}
        if category:
            sql += "AND d.category = :category\n"
            params["category"] = category
        sql += """
            GROUP BY d.id
            ORDER BY d.created_at DESC
        """

        async with get_session() as session:
            result = await session.execute(text(sql), params)
            rows = result.mappings().all()

        return [
            {
                "document_id": str(row["document_id"]),
                "title": row["title"],
                "category": row["category"],
                "doc_type": row["doc_type"],
                "chunk_count": row["chunk_count"],
                "created_at": row["created_at"].isoformat() if row["created_at"] else None,
            }
            for row in rows
        ]

    async def search(
        self,
        query: str,
        user_id: str,
        limit: int = 5,
        document_ids: Optional[list[str]] = None,
    ) -> list[dict]:
        """
        向量语义检索：
        1. query → Embedding
        2. pgvector cosine similarity 检索
        3. document_ids 非空时只在选中文档内检索（空列表等价于全量）
        """
        query_vector = self.embedding_service.embed_text(query)

        sql = """
            SELECT
                dc.content,
                dc.page_number,
                dc.chunk_index,
                d.title   AS doc_title,
                d.category,
                1 - (dc.embedding <=> CAST(:query_vec AS vector)) AS score
            FROM document_chunks dc
            JOIN documents d ON d.id = dc.document_id
            WHERE dc.user_id = :user_id
        """
        params: dict = {
            "query_vec": str(query_vector),
            "user_id": user_id,
            "limit": limit,
        }
        if document_ids:
            # 注意：text() 里 `:name::type` 不会被识别为绑定参数（`::` 会打断解析），
            # 因此显式用 CAST()。document_ids 转成 UUID，由 asyncpg 编码为 uuid[] 数组。
            sql += "AND dc.document_id = ANY(CAST(:doc_ids AS uuid[]))\n"
            params["doc_ids"] = [uuid.UUID(doc_id) for doc_id in document_ids]
        sql += """
            ORDER BY dc.embedding <=> CAST(:query_vec AS vector)
            LIMIT :limit
        """

        async with get_session() as session:
            # pgvector cosine distance（<=> 操作符，越小越相似）
            result = await session.execute(text(sql), params)
            rows = result.mappings().all()

        return [dict(row) for row in rows]
