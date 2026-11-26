import pymupdf as fitz  # PyMuPDF（新版推荐入口）
from parsers.base import BaseParser, ParsedDocument, ParsedChunk
from parsers.pdf_images import IMAGE_EXTRACTION_VERSION, PageImage, extract_page_images
from parsers.pdf_structure import PdfSection, extract_pdf_sections
from parsers.structure import SOURCE_NONE, resolve_source
from pathlib import Path
from typing import List, Optional, Sequence, Tuple
import structlog

logger = structlog.get_logger()

# PDF 的切法版本，写进 files.chunker_version。
# 2 = S1 的参数（400/120/0 + 标点对齐）但**没有节**；3 = 本节，块多出 section_idx /
# heading_path 两列。
#
# 为什么不把 base.CHUNKER_VERSION 全局升到 3：那一行会把 S1 已经按 2 切好的 DOCX /
# Markdown / TXT 也标成新配方，S4 的待办集合（chunker_version < N）凭空多出一批不需要
# 重切的文件，同时等于声称做过一次没发生的重切。PDF 的 3 是一个格式特例，就放在这个
# 格式自己的文件里（不要塞回 base.py，「这个常量到底管谁」会再次变糊）。
PDF_CHUNKER_VERSION = 3

# 扫描件判据：每页平均字符数低于这个值，几乎必然是图片型 PDF。
# 只记日志、不改上传行为——OCR 慢约 1000 倍且会丢掉字号信息，不是本单的范围。
SCANNED_CHARS_PER_PAGE = 20


class PDFParser(BaseParser):
    """PDF 文档解析器（使用 PyMuPDF）"""

    def parse_pages(self, file_path: str) -> ParsedDocument:
        """试卷路径：一页一段原文，不按 800 字切。

        试卷的问题通常按题/页定位，切块会把一道题从中间截断；这里保留页边界，
        聊天里的 read_document 工具按页读取。图照抽：同一个 doc 已经打开，多跑一遍
        `cluster_drawings` 是白捡的。
        """
        path = Path(file_path)
        if not path.exists():
            raise FileNotFoundError(f"PDF file not found: {file_path}")

        doc = fitz.open(file_path)
        chunks = []
        try:
            for page_num in range(len(doc)):
                text = doc[page_num].get_text().strip()
                if not text:
                    continue
                chunks.append(
                    ParsedChunk(
                        content=text,
                        page_number=page_num + 1,
                        chunk_index=len(chunks),
                    )
                )
            images, image_version = self._extract_images(doc, path)
            return ParsedDocument(
                title=path.stem,
                doc_type="pdf",
                file_path=file_path,
                chunks=chunks,
                images=images,
                image_extraction_version=image_version,
                metadata={"pages": len(doc), "file_size": path.stat().st_size},
            )
        finally:
            doc.close()

    def parse(self, file_path: str) -> ParsedDocument:
        """解析 PDF 文件：先收一遍逐页文本 → 抽结构 → 按档位切块。

        两条路径，**块数 / 每块 content / page_number 逐块相同**，只有「有没有节」不同：

        - 没有结构（`structure_source=none`）：逐页 `_split_text`，与 S1 一字不差；
        - 有结构：`_split_pages_by_section`，节内按页、页内还是同一个 `_chunk_spans`。

        图在**解析阶段**抽（`extract_page_images`，同一个打开着的 doc），落盘与写库
        在入库阶段——顺序反了就是「行在、盘上没有」的静默 404。
        """
        path = Path(file_path)
        if not path.exists():
            raise FileNotFoundError(f"PDF file not found: {file_path}")

        doc = fitz.open(file_path)

        try:
            page_texts = [doc[index].get_text() for index in range(len(doc))]
            pages = len(doc)
            total_chars = sum(len(text.strip()) for text in page_texts)

            structure = extract_pdf_sections(doc, page_texts)
            if structure.source == SOURCE_NONE:
                all_chunks = [
                    chunk
                    for page, text in enumerate(page_texts, 1)
                    for chunk in self._split_text(text, page_number=page)
                ]
            else:
                all_chunks = self._split_pages_by_section(
                    page_texts, structure.sections
                )

            # 闸门 4：覆盖率不足只降来源，不清已经抽到的 heading_path
            source = resolve_source(
                structure.source,
                [chunk.heading_path for chunk in all_chunks],
                file=path.name,
            )

            self._log_if_scanned(path.name, pages, total_chars)

            images, image_version = self._extract_images(doc, path)

            logger.info(
                "pdf_parsed",
                file=path.name,
                pages=pages,
                chunks=len(all_chunks),
                images=len(images),
                image_version=image_version,
                structure_source=source,
                sections=len(structure.sections),
                gate=structure.gate,
            )

            return ParsedDocument(
                title=path.stem,
                doc_type="pdf",
                file_path=file_path,
                chunks=all_chunks,
                structure_source=source,
                chunker_version=PDF_CHUNKER_VERSION,
                images=images,
                image_extraction_version=image_version,
                metadata={
                    "pages": pages,
                    "file_size": path.stat().st_size,
                    "sections": len(structure.sections),
                },
            )

        finally:
            doc.close()

    def _split_pages_by_section(
        self, page_texts: Sequence[str], sections: Sequence[PdfSection]
    ) -> List[ParsedChunk]:
        """按节切：节内按页，页内按 `_chunk_spans`。块不跨节、不跨页。

        为什么不复用 `BaseParser._split_sections`：它的签名是 `(sections, page_number)`，
        一个页码套住全体块；PDF 一节跨多页，复用就是**每一块都写节的首块页码**，而且
        静默。第二个原因见 `PdfSection` 的 docstring（`.text` 的鸭子类型）。

        为什么这个方法在 `PDFParser` 而不是基类：`page_number` 在 PDF 上是必有、在
        DOCX/Markdown 上是 NULL。把「按页」提到基类等于让其他三种格式替 PDF 的概念付费，
        还会引诱 S1 的解析器去用它。

        `chunk_index` 用 `len(chunks)` 累加、跨节不重置（接口文档 §1.1 第 1 条）：
        注意 `_split_text` 是**页内**从 0 起编号的老写法，本节不动它（切块逻辑一行不改），
        所以只有有结构的 PDF 会拿到跨页单调的 `chunk_index`。
        """
        chunks: List[ParsedChunk] = []
        for section in sections:
            for page in section.pages:
                text = page_texts[page - 1] if page - 1 < len(page_texts) else ""
                for piece, level in self._chunk_spans(text):
                    chunks.append(
                        ParsedChunk(
                            content=piece,
                            page_number=page,
                            chunk_index=len(chunks),
                            section_idx=section.index,
                            heading_path=section.heading_path or None,
                            metadata={"split_level": level},
                        )
                    )
        return chunks

    @staticmethod
    def _extract_images(
        doc, path: Path
    ) -> Tuple[List[PageImage], Optional[int]]:
        """抽图；**整份失败也只降级不抛**。

        正文已经切好、已经入库，一张图不该让整份上传失败。失败时把版本留 None
        （诚实地说「没抽成」），前端据此不显示张数——老文件不许假装「0 张图」。
        单页/单张失败在 `extract_page_images` 内部就吞掉并记 `page_image_failed`。
        """
        try:
            return extract_page_images(doc), IMAGE_EXTRACTION_VERSION
        except Exception as exc:
            logger.warning(
                "page_image_failed",
                scope="file",
                file=path.name,
                error=str(exc)[:200],
            )
            return [], None

    @staticmethod
    def _log_if_scanned(name: str, pages: int, total_chars: int) -> None:
        """每页平均字符数过低时记一条 `file_looks_scanned`。

        只记日志：这一单不引入 OCR，也不拒收——扫描件仍要能上传、能被翻到，
        只是它的正文抽不出来。日志是给「为什么这份资料一条都没命中」留的线索。
        """
        if pages <= 0:
            return
        chars_per_page = total_chars / pages
        if chars_per_page < SCANNED_CHARS_PER_PAGE:
            logger.warning(
                "file_looks_scanned",
                file=name,
                pages=pages,
                chars_per_page=round(chars_per_page, 2),
            )
