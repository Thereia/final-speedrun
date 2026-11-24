from parsers.pdf_parser import PDFParser
from parsers.docx_parser import DocxParser
from parsers.embedding import EmbeddingService
from parsers.base import ParsedDocument
from storage.database import get_session
from storage.models import DocumentFile, Chunk
from domain import FILE_CATEGORY_EXAM, FILE_CATEGORY_MATERIAL
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from sqlalchemy import text
import uuid
import structlog

from exceptions import ValidationError

logger = structlog.get_logger()


@dataclass(frozen=True)
class FileIngestResult:
    """入库结果：切片数直接回给调用方，避免为了填一个响应字段再查一次库。"""

    file_id: str
    chunk_count: int
    doc_type: str


class FileIngestionService:
    """文件入库与检索：解析 → Embedding → 写 files + chunks；检索按笔记本限定。

    去重判断不在这里做——调用方（services/file_service.py）先按 (user_id, sha256)
    查过，命中就不会走到 ingest，因此 ingest 永远只在「新文件」路径上被调用一次。

    检索的范围单位是**笔记本**：同一份文件可以被同一用户的多个笔记本引用，
    每个笔记本都是独立的检索域（ADR-001）。SQL 同时 JOIN notebook_files 与
    notebooks，把「范围」和「归属（user_id）」都放进查询本身——不再依赖调用前
    的人工校验，漏一次就是串本。
    """

    def __init__(
        self,
        embedding_service: Optional[EmbeddingService] = None,
        session_factory=get_session,
    ):
        self.embedding_service = embedding_service or EmbeddingService()
        self._session = session_factory
        self._parsers = {
            "pdf": PDFParser(),
            "docx": DocxParser(),
        }

    def _get_parser(self, doc_type: str):
        parser = self._parsers.get(doc_type)
        if not parser:
            raise ValueError(f"Unsupported file type: {doc_type}")
        return parser

    async def ingest(
        self,
        *,
        file_id: uuid.UUID,
        file_path: str,
        user_id: str,
        original_filename: str,
        sha256: str,
        size: int,
        category: str = FILE_CATEGORY_MATERIAL,
    ) -> FileIngestResult:
        """解析文档并写入新表。

        两条路径：
        - material（课件）：切块 + 向量化，供相似度检索
        - exam（试卷/作业）：按页/整份存原文，不 embedding，供 read_document 读取
        文件物理落盘由调用方（FileService）负责；这里只负责解析与入库，
        让「内容寻址去重」可以在落盘/解析之前短路。
        """
        doc_type = Path(file_path).suffix.lower().lstrip(".")
        parser = self._get_parser(doc_type)
        try:
            parsed: ParsedDocument = (
                parser.parse_pages(file_path)
                if category == FILE_CATEGORY_EXAM
                else parser.parse(file_path)
            )
        except Exception as exc:
            # 解析器对损坏文件/改名的 zip 会抛各自的格式异常（PyMuPDF 的
            # FzErrorFormat、python-docx 的 BadZipFile 等）。它们不是 AppException
            # 的子类，会一路冒到全局处理器变成英文 "Internal Server Error"，
            # 用户完全不知道发生了什么。这里统一转成 422 的可读错误。
            logger.warning(
                "document_parse_failed", file=Path(file_path).name, error=str(exc)[:200]
            )
            raise ValidationError(
                "文件无法解析，可能已损坏或格式不符（仅支持文本型 PDF 与 DOCX）"
            ) from exc

        texts = [chunk.content for chunk in parsed.chunks]
        # 试卷不向量化：省掉一次 embed_batch（大文件可能几十段）
        embeddings = (
            [None] * len(texts)
            if category == FILE_CATEGORY_EXAM
            else self.embedding_service.embed_batch(texts)
        )

        async with self._session() as session:
            session.add(
                DocumentFile(
                    id=file_id,
                    user_id=user_id,
                    sha256=sha256,
                    original_filename=original_filename,
                    doc_type=parsed.doc_type or doc_type,
                    category=category,
                    file_path=file_path,
                    size=size,
                )
            )
            # 必须先 flush 出 files 行：Chunk 有外键指向 files，而两个 ORM 类之间
            # 没有 relationship，SQLAlchemy 的 flush 顺序按表名排序（chunks 在前），
            # 直接批量 add 会撞 chunks_file_id_fkey。
            await session.flush()
            for chunk, embedding in zip(parsed.chunks, embeddings):
                session.add(
                    Chunk(
                        id=uuid.uuid4(),
                        file_id=file_id,
                        chunk_index=chunk.chunk_index,
                        content=chunk.content,
                        embedding=embedding,
                        page_number=chunk.page_number,
                    )
                )

        logger.info(
            "file_ingested",
            file_id=str(file_id),
            user_id=user_id,
            original_filename=original_filename,
            chunks=parsed.total_chunks,
            category=category,
            sha256=sha256[:12],
        )

        return FileIngestResult(
            file_id=str(file_id),
            chunk_count=parsed.total_chunks,
            doc_type=parsed.doc_type or doc_type,
        )

    async def search(
        self,
        *,
        query: str,
        notebook_id: str,
        user_id: str,
        limit: int = 5,
    ) -> list[dict]:
        """在指定笔记本内做向量检索。

        返回的每一行都带 doc_title（本笔记本内的展示名，没有则回落原始文件名）、
        score（余弦相似度，1 - 距离）、file_id 与 page_number（DOCX 是 NULL），
        直接就是 sources 帧需要的形状——前端靠后两个字段做「原文定位」。
        """
        query_vector = self.embedding_service.embed_text(query)

        sql = """
            SELECT
                c.content,
                c.page_number,
                c.chunk_index,
                f.id AS file_id,
                COALESCE(nf.display_name, f.original_filename) AS doc_title,
                1 - (c.embedding <=> CAST(:query_vec AS vector)) AS score
            FROM chunks c
            JOIN files f ON f.id = c.file_id
            JOIN notebook_files nf ON nf.file_id = c.file_id
            JOIN notebooks n ON n.id = nf.notebook_id AND n.user_id = :user_id
            WHERE nf.notebook_id = :notebook_id AND nf.is_enabled
              AND f.user_id = :user_id
              AND c.embedding IS NOT NULL
            ORDER BY c.embedding <=> CAST(:query_vec AS vector)
            LIMIT :limit
        """

        async with self._session() as session:
            result = await session.execute(
                text(sql),
                {
                    "query_vec": str(query_vector),
                    "notebook_id": uuid.UUID(str(notebook_id)),
                    "user_id": user_id,
                    "limit": limit,
                },
            )
            rows = result.mappings().all()

        return [dict(row) for row in rows]

    async def list_exam_files(self, notebook_id: str, user_id: str) -> list[dict]:
        """本笔记本里可用于 read_document 的试卷/作业列表（只列启用的）。"""
        sql = """
            SELECT f.id AS file_id,
                   COALESCE(nf.display_name, f.original_filename) AS title,
                   f.doc_type,
                   COUNT(c.id) AS segment_count
            FROM notebook_files nf
            JOIN notebooks n ON n.id = nf.notebook_id AND n.user_id = :user_id
            JOIN files f ON f.id = nf.file_id
            LEFT JOIN chunks c ON c.file_id = f.id
            WHERE nf.notebook_id = :notebook_id
              AND nf.is_enabled
              AND f.user_id = :user_id
              AND f.category = :category
            GROUP BY f.id, nf.display_name, f.original_filename, f.doc_type
            ORDER BY title
        """
        async with self._session() as session:
            rows = (
                await session.execute(
                    text(sql),
                    {
                        "notebook_id": uuid.UUID(str(notebook_id)),
                        "user_id": user_id,
                        "category": FILE_CATEGORY_EXAM,
                    },
                )
            ).mappings().all()
        return [dict(row) for row in rows]

    async def read_document(
        self,
        *,
        notebook_id: str,
        user_id: str,
        name: str,
        page_start: int | None = None,
        page_end: int | None = None,
    ) -> str:
        """按展示名读取试卷原文；可选页码范围。返回带页标的纯文本（有上限）。"""
        sql = """
            SELECT c.chunk_index, c.page_number, c.content
            FROM chunks c
            JOIN files f ON f.id = c.file_id
            JOIN notebook_files nf ON nf.file_id = c.file_id
            JOIN notebooks n ON n.id = nf.notebook_id AND n.user_id = :user_id
            WHERE nf.notebook_id = :notebook_id
              AND nf.is_enabled
              AND f.user_id = :user_id
              AND f.category = :category
              AND (
                    COALESCE(nf.display_name, f.original_filename) ILIKE :name
                 OR f.original_filename ILIKE :name
              )
        """
        params: dict = {
            "notebook_id": uuid.UUID(str(notebook_id)),
            "user_id": user_id,
            "category": FILE_CATEGORY_EXAM,
            "name": f"%{name}%",
        }
        if page_start is not None:
            sql += " AND c.page_number >= :page_start"
            params["page_start"] = page_start
        if page_end is not None:
            sql += " AND c.page_number <= :page_end"
            params["page_end"] = page_end
        sql += " ORDER BY c.chunk_index"

        async with self._session() as session:
            rows = (await session.execute(text(sql), params)).mappings().all()

        if not rows:
            return ""
        parts = []
        for row in rows:
            head = f"（第 {row['page_number']} 页）\n" if row["page_number"] else ""
            parts.append(head + row["content"])
        # 单次读取上限：试卷很长时也不能把整本塞进上下文
        return "\n\n".join(parts)[:12000]
