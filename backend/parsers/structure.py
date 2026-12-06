
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Iterable, Optional, Sequence

import structlog

logger = structlog.get_logger()

SOURCE_HEADING = "heading"
SOURCE_OUTLINE = "outline"
SOURCE_TREE = "tree"
SOURCE_TOC = "toc"
SOURCE_NONE = "none"

MIN_HEADINGS = 3
MAX_HEADING_CHARS = 80
REPEAT_HEADING_RATIO = 0.6
MIN_COVERAGE = 0.5

DOCX_TOC_HEADING_LEVEL = 9

_HEADING_STYLE_ID = re.compile(r"^Heading([1-9])$")
_HEADING_STYLE_NAME = re.compile(r"^(?:Heading|标题) ?([1-9])$")


@dataclass(frozen=True)
class Section:

    index: int
    heading_path: str
    text: str


@dataclass(frozen=True)
class Structure:

    source: str
    sections: tuple[Section, ...]

    @property
    def section_count(self) -> int:
        return len(self.sections)



_Entry = tuple[Optional[int], str]


def _whole(entries: Sequence[_Entry]) -> tuple[Section, ...]:
    text = "\n\n".join(t for _, t in entries if t and t.strip()).strip()
    return (Section(index=0, heading_path="", text=text),) if text else tuple()


def _sections(entries: Sequence[_Entry]) -> tuple[Section, ...]:
    sections: list[Section] = []
    stack: list[tuple[int, str]] = []
    body: list[str] = []

    def flush() -> None:
        text = "\n\n".join(part for part in body if part.strip()).strip()
        body.clear()
        if text:
            path = " > ".join(title for _, title in stack)
            sections.append(
                Section(index=len(sections), heading_path=path, text=text)
            )

    for level, text in entries:
        if level is None:
            if text and text.strip():
                body.append(text)
            continue
        flush()
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, text))
    flush()

    return tuple(sections)


def _repeats_too_much(titles: Sequence[str]) -> bool:
    if len(titles) < 2:
        return False
    most = max(Counter(titles).values())
    return most / len(titles) >= REPEAT_HEADING_RATIO


def _assemble(entries: Sequence[_Entry], source: str) -> Structure:
    headings = [text for level, text in entries if level is not None]

    if len(headings) < MIN_HEADINGS:
        return Structure(source=SOURCE_NONE, sections=_whole(entries))

    sections = _sections(entries)
    if not sections:
        return Structure(source=SOURCE_NONE, sections=_whole(entries))

    if _repeats_too_much(headings):
        logger.info(
            "structure_repeated_heading",
            headings=len(headings),
            most_repeated=max(Counter(headings).values()),
        )
        return Structure(source=SOURCE_NONE, sections=sections)

    return Structure(source=source, sections=sections)




def resolve_source(
    declared: str,
    heading_paths: Iterable[Optional[str]],
    *,
    file: str = "",
) -> str:
    if declared == SOURCE_NONE:
        return SOURCE_NONE
    paths = list(heading_paths)
    if not paths:
        return SOURCE_NONE
    covered = sum(1 for path in paths if path)
    ratio = covered / len(paths)
    if ratio < MIN_COVERAGE:
        logger.warning(
            "structure_low_coverage",
            file=file,
            covered=covered,
            chunks=len(paths),
            ratio=round(ratio, 3),
        )
        return SOURCE_NONE
    return declared




_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_PPR = _W + "pPr"
_OUTLINE_LVL = _W + "outlineLvl"
_VAL = _W + "val"


def _ppr_outline_level(element) -> Optional[int]:
    if element is None:
        return None
    try:
        ppr = element.find(_PPR)
    except (AttributeError, TypeError):
        return None
    node = None if ppr is None else ppr.find(_OUTLINE_LVL)
    if node is None:
        return None
    try:
        return int(node.get(_VAL))
    except (TypeError, ValueError):
        return None


def _style_outline_level(style) -> Optional[int]:
    seen: set[str] = set()
    while style is not None:
        marker = getattr(style, "style_id", None) or getattr(style, "name", "") or ""
        if marker in seen:
            break
        seen.add(marker)
        level = _ppr_outline_level(getattr(style, "element", None))
        if level is not None:
            return level
        style = getattr(style, "base_style", None)
    return None


def _paragraph_outline_level(paragraph) -> Optional[int]:
    own = _ppr_outline_level(getattr(paragraph, "_p", None))
    if own is not None:
        return own

    style = getattr(paragraph, "style", None)
    level = _style_outline_level(style)
    if level is not None:
        return level

    style_id = (getattr(style, "style_id", None) or "") if style is not None else ""
    match = _HEADING_STYLE_ID.match(style_id)
    if match:
        return int(match.group(1)) - 1

    name = ((getattr(style, "name", None) or "") if style is not None else "").strip()
    match = _HEADING_STYLE_NAME.match(name)
    if match:
        return int(match.group(1)) - 1
    return None


def extract_docx_sections(file_path: str) -> Structure:
    from docx import Document

    doc = Document(file_path)
    entries: list[_Entry] = []
    for paragraph in doc.paragraphs:
        text = paragraph.text.strip()
        if not text:
            continue
        level = _paragraph_outline_level(paragraph)
        if level is None or level >= DOCX_TOC_HEADING_LEVEL or len(text) > MAX_HEADING_CHARS:
            entries.append((None, text))
        else:
            entries.append((level + 1, text))

    return _assemble(entries, SOURCE_OUTLINE)



_FENCE_OPEN = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_ATX_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")


def extract_markdown_sections(text: str) -> Structure:
    entries: list[_Entry] = []
    body: list[str] = []
    fence: Optional[str] = None

    def flush() -> None:
        joined = "\n".join(body).strip()
        body.clear()
        if joined:
            entries.append((None, joined))

    for line in text.splitlines():
        stripped = line.strip()

        if fence is not None:
            body.append(line)
            if stripped.startswith(fence):
                fence = None
            continue

        opening = _FENCE_OPEN.match(line)
        if opening:
            fence = opening.group(1)[:3]
            body.append(line)
            continue

        match = _ATX_HEADING.match(stripped)
        if match is None:
            body.append(line)
            continue

        title = match.group(2).strip()
        flush()
        if not title or len(title) > MAX_HEADING_CHARS:
            body.append(title or stripped)
            continue
        entries.append((len(match.group(1)), title))

    flush()
    return _assemble(entries, SOURCE_HEADING)




def extract_plain_text(text: str) -> Structure:
    return _assemble([(None, text)], SOURCE_NONE)
