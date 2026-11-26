"""纯文本解析器：没有结构，按长度切，但**不拒收**。

「没有结构」是终态分支而不是错误：语料体检里 26 份文件有一半两个结构来源都没有，
所以一定有一条「按长度切」的路要走得通。TXT 就是这条路的入口。
"""

from pathlib import Path

import structlog

from parsers.base import BaseParser, ParsedChunk, ParsedDocument, read_text_file
from parsers.structure import extract_plain_text, resolve_source

logger = structlog.get_logger()


class TxtParser(BaseParser):
    """没有结构：整份当成一节，按 400 字切。"""

    def parse_pages(self, file_path: str) -> ParsedDocument:
        """试卷路径：整份原文一段，不切块、不向量化。"""
        path = Path(file_path)
        if not path.exists():
            raise FileNotFoundError(f"TXT file not found: {file_path}")

        text = read_text_file(file_path).strip()
        chunks = (
            [ParsedChunk(content=text, page_number=None, chunk_index=0)] if text else []
        )
        return ParsedDocument(
            title=path.stem,
            doc_type="txt",
            file_path=file_path,
            chunks=chunks,
            metadata={"file_size": path.stat().st_size},
        )

    def parse(self, file_path: str) -> ParsedDocument:
        """解析 TXT 文件。"""
        path = Path(file_path)
        if not path.exists():
            raise FileNotFoundError(f"TXT file not found: {file_path}")

        structure = extract_plain_text(read_text_file(file_path))
        chunks = self._split_sections(structure.sections)
        source = resolve_source(
            structure.source,
            [chunk.heading_path for chunk in chunks],
            file=path.name,
        )

        logger.info(
            "txt_parsed",
            file=path.name,
            chunks=len(chunks),
            structure_source=source,
        )

        return ParsedDocument(
            title=path.stem,
            doc_type="txt",
            file_path=file_path,
            chunks=chunks,
            structure_source=source,
            metadata={"file_size": path.stat().st_size},
        )
