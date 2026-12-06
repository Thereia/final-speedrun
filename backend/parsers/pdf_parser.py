import pymupdf as fitz
from parsers.base import BaseParser, ParsedDocument, ParsedChunk
from parsers.pdf_images import IMAGE_EXTRACTION_VERSION, PageImage, extract_page_images
from parsers.pdf_structure import PdfSection, extract_pdf_sections
from parsers.structure import SOURCE_NONE, resolve_source
from pathlib import Path
from typing import List, Optional, Sequence, Tuple
import structlog

logger = structlog.get_logger()

PDF_CHUNKER_VERSION = 3

SCANNED_CHARS_PER_PAGE = 20


class PDFParser(BaseParser):

    def parse_pages(self, file_path: str) -> ParsedDocument:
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
