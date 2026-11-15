from docx import Document
from parsers.base import BaseParser, ParsedDocument, ParsedChunk
from pathlib import Path
import structlog

logger = structlog.get_logger()


class DocxParser(BaseParser):
    """DOCX 文档解析器（使用 python-docx）"""

    def parse(self, file_path: str) -> ParsedDocument:
        """解析 DOCX 文件"""
        path = Path(file_path)
        if not path.exists():
            raise FileNotFoundError(f"DOCX file not found: {file_path}")

        doc = Document(file_path)

        # 提取所有段落文本（跳过空段落）
        paragraphs = [p.text.strip() for p in doc.paragraphs if p.text.strip()]

        # 合并全文后按统一逻辑切分（DOCX 没有页码概念）
        full_text = "\n\n".join(paragraphs)
        all_chunks = self._split_text(full_text)

        logger.info(
            "docx_parsed",
            file=path.name,
            paragraphs=len(paragraphs),
            chunks=len(all_chunks),
        )

        return ParsedDocument(
            title=path.stem,
            doc_type="docx",
            file_path=file_path,
            chunks=all_chunks,
            metadata={
                "paragraphs": len(paragraphs),
                "file_size": path.stat().st_size,
            },
        )
