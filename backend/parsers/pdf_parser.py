import pymupdf as fitz  # PyMuPDF（新版推荐入口）
from parsers.base import BaseParser, ParsedDocument, ParsedChunk
from parsers.structure import SOURCE_NONE
from pathlib import Path
import structlog

logger = structlog.get_logger()

# 扫描件判据：每页平均字符数低于这个值，几乎必然是图片型 PDF。
# 只记日志、不改上传行为——OCR 慢约 1000 倍且会丢掉字号信息，不是本单的范围。
SCANNED_CHARS_PER_PAGE = 20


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
        """解析 PDF 文件。

        S1 只改参数（400/120/0 + 标点对齐），**结构提取仍然是 S3 的事**：这里依然
        按页切，`structure_source` 固定 `none`。
        """
        path = Path(file_path)
        if not path.exists():
            raise FileNotFoundError(f"PDF file not found: {file_path}")

        doc = fitz.open(file_path)
        all_chunks = []
        total_chars = 0

        try:
            for page_num in range(len(doc)):
                page = doc[page_num]
                text = page.get_text()
                total_chars += len(text.strip())

                # 按页切分文本
                page_chunks = self._split_text(text, page_number=page_num + 1)
                all_chunks.extend(page_chunks)

            pages = len(doc)
            self._log_if_scanned(path.name, pages, total_chars)

            logger.info(
                "pdf_parsed",
                file=path.name,
                pages=pages,
                chunks=len(all_chunks),
                structure_source=SOURCE_NONE,
            )

            return ParsedDocument(
                title=path.stem,
                doc_type="pdf",
                file_path=file_path,
                chunks=all_chunks,
                structure_source=SOURCE_NONE,
                metadata={
                    "pages": pages,
                    "file_size": path.stat().st_size,
                },
            )

        finally:
            doc.close()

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
