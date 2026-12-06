
from pathlib import Path

import structlog

from parsers.base import BaseParser, ParsedChunk, ParsedDocument, read_text_file
from parsers.structure import extract_markdown_sections, resolve_source

logger = structlog.get_logger()


class MarkdownParser(BaseParser):

    def parse_pages(self, file_path: str) -> ParsedDocument:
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
        path = Path(file_path)
        if not path.exists():
            raise FileNotFoundError(f"Markdown file not found: {file_path}")

        structure = extract_markdown_sections(read_text_file(file_path))
        chunks = self._split_sections(structure.sections)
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
    return path.suffix.lower().lstrip(".")
