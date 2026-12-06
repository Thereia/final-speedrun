from parsers.pdf_parser import PDFParser
from parsers.docx_parser import DocxParser
from parsers.markdown_parser import MarkdownParser
from parsers.txt_parser import TxtParser
from parsers.embedding import EmbeddingService
from parsers.base import ParsedDocument
from storage.database import get_session
from modules.files.repository import FileRepository
from storage.models import Chunk, DocumentFile, PageImage
from storage.vector_store import VectorStore, build_vector_store
from modules.files.store import FILE_STORE_DIR, write_page_images
from domain import FILE_CATEGORY_EXAM, FILE_CATEGORY_MATERIAL
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
import asyncio
import time
import uuid
import structlog

from exceptions import UpstreamError, ValidationError

logger = structlog.get_logger()

SEARCH_EMBED_BUDGET_S = 30.0
INGEST_EMBED_BUDGET_S = 120.0


@dataclass(frozen=True)
class FileIngestResult:

    file_id: str
    chunk_count: int
    doc_type: str


class FileIngestionService:

    def __init__(
        self,
        embedding_service: Optional[EmbeddingService] = None,
        session_factory=get_session,
        vector_store: Optional[VectorStore] = None,
    ):
        self.embedding_service = embedding_service or EmbeddingService()
        self._session = session_factory
        self._files = FileRepository()
        self.vector_store = vector_store or build_vector_store(session_factory)
        self._parsers = {
            "pdf": PDFParser(),
            "docx": DocxParser(),
            "md": MarkdownParser(),
            "markdown": MarkdownParser(),
            "txt": TxtParser(),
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
        file_store_dir: str | Path | None = None,
    ) -> FileIngestResult:
        doc_type = Path(file_path).suffix.lower().lstrip(".")
        parser = self._get_parser(doc_type)
        parse = parser.parse_pages if category == FILE_CATEGORY_EXAM else parser.parse
        try:
            parsed: ParsedDocument = await asyncio.to_thread(parse, file_path)
        except Exception as exc:
            logger.warning(
                "document_parse_failed", file=Path(file_path).name, error=str(exc)[:200]
            )
            raise ValidationError(
                "文件无法解析，可能已损坏或格式不符"
                "（仅支持文本型 PDF、DOCX、Markdown 与 TXT）"
            ) from exc

        store_root = Path(file_store_dir) if file_store_dir is not None else FILE_STORE_DIR
        write_page_images(store_root, file_id, parsed.images)

        texts = [chunk.content for chunk in parsed.chunks]
        embeddings = (
            [None] * len(texts)
            if category == FILE_CATEGORY_EXAM
            else await asyncio.to_thread(
                self.embedding_service.embed_batch,
                texts,
                deadline_at=time.monotonic() + INGEST_EMBED_BUDGET_S,
            )
        )
        if len(embeddings) != len(texts):
            raise UpstreamError(
                f"向量条数与切片数不一致：{len(embeddings)} 条向量 vs {len(texts)} 段正文"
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
                    chunker_version=parsed.chunker_version,
                    structure_source=parsed.structure_source,
                    image_extraction_version=parsed.image_extraction_version,
                )
            )
            await session.flush()
            await self._files.delete_page_images(session, file_id)
            for image in parsed.images:
                session.add(
                    PageImage(
                        file_id=file_id,
                        page_number=image.page_number,
                        image_index=image.image_index,
                        width=image.width,
                        height=image.height,
                        source_width=image.source_width,
                        source_height=image.source_height,
                        bytes=len(image.data),
                        ext=image.ext,
                        source=image.source,
                    )
                )
            for chunk, embedding in zip(parsed.chunks, embeddings):
                session.add(
                    Chunk(
                        id=uuid.uuid4(),
                        file_id=file_id,
                        chunk_index=chunk.chunk_index,
                        content=chunk.content,
                        embedding=embedding,
                        page_number=chunk.page_number,
                        section_idx=chunk.section_idx,
                        heading_path=chunk.heading_path,
                    )
                )

        logger.info(
            "file_ingested",
            file_id=str(file_id),
            user_id=user_id,
            original_filename=original_filename,
            chunks=parsed.total_chunks,
            images=len(parsed.images),
            category=category,
            structure_source=parsed.structure_source,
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
        file_ids: list[str] | None = None,
    ) -> list[dict]:
        query_vector = await asyncio.to_thread(
            self.embedding_service.embed_text,
            query,
            deadline_at=time.monotonic() + SEARCH_EMBED_BUDGET_S,
        )
        return await self.vector_store.search(
            query_vector,
            notebook_id=notebook_id,
            user_id=user_id,
            limit=limit,
            file_ids=file_ids,
            query_text=query,
        )

    async def list_exam_files(
        self,
        notebook_id: str,
        user_id: str,
        file_ids: list[str] | None = None,
    ) -> list[dict]:
        return await self.vector_store.list_exam_files(
            notebook_id, user_id, file_ids=file_ids
        )

    async def read_document(
        self,
        *,
        notebook_id: str,
        user_id: str,
        name: str,
        page_start: int | None = None,
        page_end: int | None = None,
    ) -> str:
        return await self.vector_store.read_document(
            notebook_id=notebook_id,
            user_id=user_id,
            name=name,
            page_start=page_start,
            page_end=page_end,
        )
