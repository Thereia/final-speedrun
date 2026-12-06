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

# embedding 的两笔预算（秒）。**预算上浮到调用方**：EmbeddingService 不再自带
# 「一次调用给多久」，「这次是检索路径上用户在等，还是入库时后台在跑」只有这里知道。
#
# 检索 30s：它在对话首字路径上，且一次检索本身是有界的（一次 embed + 一条 SQL）。
# 不是「跟整轮 240s 走」：超了就是上游坏，不该让用户陪着等到 240s。
SEARCH_EMBED_BUDGET_S = 30.0
# 入库整批 120s（不是「30s × 批数」）：后者没有总上限，300 块的课件 = 12 批 = 360s，
# 一个上传就占住默认线程池里的一条线程 6 分钟，几个大文件同时传，对话里的
# to_thread 全部排队。
INGEST_EMBED_BUDGET_S = 120.0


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
        vector_store: Optional[VectorStore] = None,
    ):
        self.embedding_service = embedding_service or EmbeddingService()
        self._session = session_factory
        # 页图行的语句在 storage/file_repository.py；files / chunks 走 ORM（见 ingest）
        self._files = FileRepository()
        # 检索 SQL 在 storage/vector_store.py；这里只保留 embedding 与入库。
        # 默认实现与原来一样用同一个 session_factory，现有测试注入的库照旧生效。
        self.vector_store = vector_store or build_vector_store(session_factory)
        self._parsers = {
            "pdf": PDFParser(),
            "docx": DocxParser(),
            # .md / .markdown 后缀不同但解析器相同；doc_type 仍按后缀写，查库时能看出来源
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
        """解析文档并写入新表。

        两条路径：
        - material（课件）：切块 + 向量化，供相似度检索
        - exam（试卷/作业）：按页/整份存原文，不 embedding，供 read_document 读取
        文件物理落盘由调用方（FileService）负责；这里只负责解析与入库，
        让「内容寻址去重」可以在落盘/解析之前短路。

        **页图是例外：图由这里落盘**，在写库之前。顺序反了就是「行在、盘上没有」
        的静默 404；而图又必须和 files/chunks/page_images 行在同一个调用栈里，
        才能保证「落盘在前、写库在后」。`file_store_dir` 就是调用方的落盘根（默认
        `FILE_STORE_DIR`，页图落在它下面的 `pages/{file_id}/`），测试注入 tmp_path
        时图跟着走，不会往仓库里写图。
        """
        doc_type = Path(file_path).suffix.lower().lstrip(".")
        parser = self._get_parser(doc_type)
        # 解析（含 PDF 抽图）是同步的、毫秒到秒级：441 页的教材正文 + 抽图约 4.4 秒。
        # 直接在协程里跑会把整个事件循环按住，所以统一丢进线程池。
        parse = parser.parse_pages if category == FILE_CATEGORY_EXAM else parser.parse
        try:
            parsed: ParsedDocument = await asyncio.to_thread(parse, file_path)
        except Exception as exc:
            # 解析器对损坏文件/改名的 zip 会抛各自的格式异常（PyMuPDF 的
            # FzErrorFormat、python-docx 的 BadZipFile 等）。它们不是 AppException
            # 的子类，会一路冒到全局处理器变成英文 "Internal Server Error"，
            # 用户完全不知道发生了什么。这里统一转成 422 的可读错误。
            logger.warning(
                "document_parse_failed", file=Path(file_path).name, error=str(exc)[:200]
            )
            raise ValidationError(
                "文件无法解析，可能已损坏或格式不符"
                "（仅支持文本型 PDF、DOCX、Markdown 与 TXT）"
            ) from exc

        # 图先落盘：写库在下面那个事务里，反过来会留下「行在、盘上没有」
        store_root = Path(file_store_dir) if file_store_dir is not None else FILE_STORE_DIR
        write_page_images(store_root, file_id, parsed.images)

        texts = [chunk.content for chunk in parsed.chunks]
        # 试卷不向量化：省掉一次 embed_batch（大文件可能几十段）。
        # 课件走 to_thread：embedding 是**同步** SDK 调用，直接在协程里跑会把整个
        # 事件循环按住（对话流式输出、别的请求一起等），一条慢请求就是全站卡住。
        embeddings = (
            [None] * len(texts)
            if category == FILE_CATEGORY_EXAM
            else await asyncio.to_thread(
                self.embedding_service.embed_batch,
                texts,
                deadline_at=time.monotonic() + INGEST_EMBED_BUDGET_S,
            )
        )
        # 双保险：embedding 服务自己已断言过条数，这里再断言一次是因为下面那个
        # zip() 少返就**静默丢尾块**——文件照入库、chunk_count 还是全量，用户以为
        # 存进去了，检索却永远少最后几页。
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
                    # NULL = 没抽成/没抽过，1 = 按 S2 的抽法抽过（单页失败不影响它）
                    image_extraction_version=parsed.image_extraction_version,
                )
            )
            # 必须先 flush 出 files 行：Chunk 有外键指向 files，而两个 ORM 类之间
            # 没有 relationship，SQLAlchemy 的 flush 顺序按表名排序（chunks 在前），
            # 直接批量 add 会撞 chunks_file_id_fkey。
            await session.flush()
            # 页图按 file_id 幂等：S4 重切会在同一个 file_id 上再走一遍 ingest，
            # 先把旧行删干净再写，否则张数会翻倍（目录同理，在写盘那一步清了）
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
        """在指定笔记本内做向量检索。

        返回的每一行都带 doc_title（本笔记本内的展示名，没有则回落原始文件名）、
        score（余弦相似度，1 - 距离）、file_id 与 page_number（DOCX 是 NULL），
        直接就是 sources 帧需要的形状——前端靠后两个字段做「原文定位」。

        `file_ids` 给了就只在这些文件里检索（出题时用户勾选的资料）；None 不限定。
        """
        # 同样是同步 SDK 调用：塞进线程，别让一次检索把事件循环按住
        query_vector = await asyncio.to_thread(
            self.embedding_service.embed_text,
            query,
            deadline_at=time.monotonic() + SEARCH_EMBED_BUDGET_S,
        )
        # `query_text` 多给一路关键词检索：纯向量在这批课件上会被「对什么都像」的
        # 碎片占掉前三名（实测 4 个碎块合计占 35% 的前 5 名额）。融合只改顺序，
        # 不清空、不截断——两路都没命中时返回空，与改造前一致。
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
        """本笔记本里可用于 read_document 的试卷/作业列表（只列启用的）。"""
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
        """按展示名读取试卷原文；可选页码范围。返回带页标的纯文本（有上限）。"""
        return await self.vector_store.read_document(
            notebook_id=notebook_id,
            user_id=user_id,
            name=name,
            page_start=page_start,
            page_end=page_end,
        )
