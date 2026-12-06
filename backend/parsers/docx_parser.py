from pathlib import Path
import structlog
from docx import Document

from parsers.base import BaseParser, ParsedChunk, ParsedDocument
from parsers.structure import extract_docx_sections, resolve_source

logger = structlog.get_logger()


class DocxParser(BaseParser):

    def parse_pages(self, file_path: str) -> ParsedDocument:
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
        path = Path(file_path)
        if not path.exists():
            raise FileNotFoundError(f"DOCX file not found: {file_path}")

        structure = extract_docx_sections(file_path)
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
