"""Markdown 文档解析器：`#` 的个数即层级，代码围栏里的 `#` 不算标题。"""

from pathlib import Path

import structlog

from parsers.base import BaseParser, ParsedChunk, ParsedDocument, read_text_file
from parsers.structure import extract_markdown_sections, resolve_source

logger = structlog.get_logger()


class MarkdownParser(BaseParser):
    """按标题切节，节内再按 400 字递归切。

    Markdown 的标题层级是**格式自带的**，零推断——这是它比 DOCX 可靠的地方，
    也是先做它的原因。
    """

    def parse_pages(self, file_path: str) -> ParsedDocument:
        """试卷路径：整份原文一段，不切块、不向量化（与 PDF/DOCX 的试卷路径一致）。"""
        path = Path(file_path)
        if not path.exists():
            raise FileNotFoundError(f"Markdown file not found: {file_path}")

        text = read_text_file(file_path).strip()
        chunks = (
            [ParsedChunk(content=text, page_number=None, chunk_index=0)] if text else []
        )
        return ParsedDocument(
            title=path.stem,
            doc_type=_doc_type(path),
            file_path=file_path,
            chunks=chunks,
            metadata={"file_size": path.stat().st_size},
        )

    def parse(self, file_path: str) -> ParsedDocument:
        """解析 Markdown 文件。"""
        path = Path(file_path)
        if not path.exists():
            raise FileNotFoundError(f"Markdown file not found: {file_path}")

        structure = extract_markdown_sections(read_text_file(file_path))
        chunks = self._split_sections(structure.sections)
        # 覆盖率闸门要等块切完才知道（按块算，不按节算）
        source = resolve_source(
            structure.source,
            [chunk.heading_path for chunk in chunks],
            file=path.name,
        )

        logger.info(
            "markdown_parsed",
            file=path.name,
            sections=structure.section_count,
            chunks=len(chunks),
            structure_source=source,
        )

        return ParsedDocument(
            title=path.stem,
            doc_type=_doc_type(path),
            file_path=file_path,
            chunks=chunks,
            structure_source=source,
            metadata={
                "sections": structure.section_count,
                "file_size": path.stat().st_size,
            },
        )


def _doc_type(path: Path) -> str:
    """.md → md，.markdown → markdown：doc_type 跟着后缀走，别把两种后缀混成一个。"""
    return path.suffix.lower().lstrip(".")
