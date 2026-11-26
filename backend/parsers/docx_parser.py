from pathlib import Path
import structlog
from docx import Document

from parsers.base import BaseParser, ParsedChunk, ParsedDocument
from parsers.structure import extract_docx_sections, resolve_source

logger = structlog.get_logger()


class DocxParser(BaseParser):
    """DOCX 文档解析器（使用 python-docx）。

    **按大纲级别切节，不读样式名。** 中文 Word 里 `style.name` 可能是「标题 1」，
    也可能是「Heading 1」，取决于导出工具；`w:outlineLvl` 与界面语言、样式名、
    样式 id 全都无关，是唯一可靠的依据（见 parsers/structure.py）。
    """

    def parse_pages(self, file_path: str) -> ParsedDocument:
        """试卷路径：整份原文一段（DOCX 没有页概念），不切块、不向量化。"""
        path = Path(file_path)
        if not path.exists():
            raise FileNotFoundError(f"DOCX file not found: {file_path}")

        doc = Document(file_path)
        paragraphs = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
        text = "\n\n".join(paragraphs)
        chunks = (
            [ParsedChunk(content=text, page_number=None, chunk_index=0)]
            if text
            else []
        )
        return ParsedDocument(
            title=path.stem,
            doc_type="docx",
            file_path=file_path,
            chunks=chunks,
            metadata={"paragraphs": len(paragraphs), "file_size": path.stat().st_size},
        )

    def parse(self, file_path: str) -> ParsedDocument:
        """解析 DOCX 文件：抽出节 → 节内切块 → 跑覆盖率闸门。"""
        path = Path(file_path)
        if not path.exists():
            raise FileNotFoundError(f"DOCX file not found: {file_path}")

        structure = extract_docx_sections(file_path)
        # 块不跨节：每个块只属于一个 section_idx
        chunks = self._split_sections(structure.sections)
        source = resolve_source(
            structure.source,
            [chunk.heading_path for chunk in chunks],
            file=path.name,
        )

        logger.info(
            "docx_parsed",
            file=path.name,
            sections=structure.section_count,
            chunks=len(chunks),
            structure_source=source,
        )

        return ParsedDocument(
            title=path.stem,
            doc_type="docx",
            file_path=file_path,
            chunks=chunks,
            structure_source=source,
            metadata={
                "sections": structure.section_count,
                "file_size": path.stat().st_size,
            },
        )
