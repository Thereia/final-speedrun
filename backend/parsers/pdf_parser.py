import pymupdf as fitz  # PyMuPDF（新版推荐入口）
from parsers.base import BaseParser, ParsedDocument, ParsedChunk
from pathlib import Path
import structlog

logger = structlog.get_logger()


class PDFParser(BaseParser):
    """PDF 文档解析器（使用 PyMuPDF）"""

    def parse_pages(self, file_path: str) -> ParsedDocument:
        """试卷路径：一页一段原文，不按 800 字切。

        试卷的问题通常按题/页定位，切块会把一道题从中间截断；这里保留页边界，
        聊天里的 read_document 工具按页读取。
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
            return ParsedDocument(
                title=path.stem,
                doc_type="pdf",
                file_path=file_path,
                chunks=chunks,
                metadata={"pages": len(doc), "file_size": path.stat().st_size},
            )
        finally:
            doc.close()

    def parse(self, file_path: str) -> ParsedDocument:
        """解析 PDF 文件"""
        path = Path(file_path)
        if not path.exists():
            raise FileNotFoundError(f"PDF file not found: {file_path}")

        doc = fitz.open(file_path)
        all_chunks = []

        try:
            for page_num in range(len(doc)):
                page = doc[page_num]
                text = page.get_text()

                # 按页切分文本
                page_chunks = self._split_text(text, page_number=page_num + 1)
                all_chunks.extend(page_chunks)

            logger.info(
                "pdf_parsed",
                file=path.name,
                pages=len(doc),
                chunks=len(all_chunks),
            )

            return ParsedDocument(
                title=path.stem,
                doc_type="pdf",
                file_path=file_path,
                chunks=all_chunks,
                metadata={
                    "pages": len(doc),
                    "file_size": path.stat().st_size,
                },
            )

        finally:
            doc.close()
