from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, List, Optional, Sequence

if TYPE_CHECKING:
    from parsers.pdf_images import PageImage

CHUNKER_VERSION = 2

SPLIT_PARAGRAPH = "\n\n"
SPLIT_NEWLINE = "\n"
SPLIT_SENTENCE = "。！？；"
SPLIT_CLAUSE = "，"
SPLIT_HARD = "hard"
SPLIT_END = "end"


@dataclass
class ParsedChunk:
    content: str
    page_number: Optional[int] = None
    chunk_index: int = 0
    section_idx: Optional[int] = None
    heading_path: Optional[str] = None
    metadata: dict = field(default_factory=dict)


@dataclass
class ParsedDocument:
    title: str
    doc_type: str
    file_path: str
    chunks: List[ParsedChunk] = field(default_factory=list)
    structure_source: str = "none"
    chunker_version: int = CHUNKER_VERSION
    metadata: dict = field(default_factory=dict)
    images: List["PageImage"] = field(default_factory=list)
    image_extraction_version: Optional[int] = None

    @property
    def total_chunks(self) -> int:
        return len(self.chunks)

    @property
    def full_text(self) -> str:
        return "\n\n".join(c.content for c in self.chunks)


class BaseParser(ABC):

    CHUNK_SIZE = 400
    CHUNK_OVERLAP = 0
    MIN_CHUNK_SIZE = 120
    HARD_SPLIT_OVERLAP = 50

    SENTENCE_STOPS = SPLIT_SENTENCE
    CLAUSE_STOPS = SPLIT_CLAUSE

    @abstractmethod
    def parse(self, file_path: str) -> ParsedDocument:
        """解析文档，返回 ParsedDocument"""


    def _split_text(
        self, text: str, page_number: Optional[int] = None
    ) -> List[ParsedChunk]:
        return [
            ParsedChunk(
                content=piece,
                page_number=page_number,
                chunk_index=index,
                metadata={"split_level": level},
            )
            for index, (piece, level) in enumerate(self._chunk_spans(text))
        ]

    def _split_sections(
        self, sections: Sequence, page_number: Optional[int] = None
    ) -> List[ParsedChunk]:
        chunks: List[ParsedChunk] = []
        for section in sections:
            for piece, level in self._chunk_spans(section.text):
                chunks.append(
                    ParsedChunk(
                        content=piece,
                        page_number=page_number,
                        chunk_index=len(chunks),
                        section_idx=section.index,
                        heading_path=section.heading_path or None,
                        metadata={"split_level": level},
                    )
                )
        return chunks

    def _chunk_spans(self, text: str) -> List[tuple[str, str]]:
        text = text.strip()
        if not text:
            return []

        pieces: List[tuple[str, str]] = []
        start = 0
        total = len(text)

        while start < total:
            end = min(start + self.CHUNK_SIZE, total)
            if end >= total:
                boundary, level = total, SPLIT_END
            else:
                boundary, level = self._split_point(text, start, end)

            piece = text[start:boundary].strip()
            if piece:
                pieces.append((piece, level))

            if boundary >= total:
                break
            overlap = self.HARD_SPLIT_OVERLAP if level == SPLIT_HARD else self.CHUNK_OVERLAP
            start = max(boundary - overlap, start + 1)

        return pieces

    def _split_point(self, text: str, start: int, end: int) -> tuple[int, str]:
        floor = min(start + self.MIN_CHUNK_SIZE, end)

        paragraph = text.rfind(SPLIT_PARAGRAPH, floor, end)
        if paragraph >= floor:
            return min(paragraph + 2, end), SPLIT_PARAGRAPH

        newline = text.rfind(SPLIT_NEWLINE, floor, end)
        if newline >= floor:
            return newline + 1, SPLIT_NEWLINE

        sentence = _rfind_any(text, self.SENTENCE_STOPS, floor, end)
        if sentence >= 0:
            return sentence + 1, SPLIT_SENTENCE

        clause = _rfind_any(text, self.CLAUSE_STOPS, floor, end)
        if clause >= 0:
            return clause + 1, SPLIT_CLAUSE

        return end, SPLIT_HARD


def _rfind_any(text: str, stops: str, floor: int, end: int) -> int:
    index = min(end, len(text)) - 1
    while index >= floor:
        if text[index] in stops:
            return index
        index -= 1
    return -1


def read_text_file(file_path: str) -> str:
    raw = Path(file_path).read_bytes()
    for encoding in ("utf-8-sig", "gbk"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")
