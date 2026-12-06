
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Sequence

import pymupdf as fitz
import structlog

from parsers.structure import (
    MAX_HEADING_CHARS,
    MIN_HEADINGS,
    REPEAT_HEADING_RATIO,
    SOURCE_NONE,
    SOURCE_TOC,
    SOURCE_TREE,
)

logger = structlog.get_logger()

MIN_HEADING_CHARS = 2

_TREE_FLAGS = fitz.TEXT_COLLECT_STRUCTURE | (
    fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES
)

_ROLE_LEVEL = {"H1": 1, "H2": 2, "H3": 3, "H4": 4, "H5": 5, "H6": 6, "Title": 1}

_TOC_PREFIX = re.compile(r"^\s*(?:Slide|幻灯片)\s*\d+\s*[:：]\s*")


@dataclass(frozen=True)
class PdfSection:

    index: int
    heading_path: str
    pages: tuple[int, ...]


@dataclass(frozen=True)
class PdfStructure:

    source: str
    sections: tuple[PdfSection, ...]
    headings: int = 0
    gate: str = "ok"




def extract_pdf_sections(doc, page_texts: Sequence[str]) -> PdfStructure:
    pages = len(page_texts)
    try:
        return _extract(doc, page_texts)
    except Exception as exc:  # noqa: BLE001 —— 见 docstring：失败降级，不抛
        logger.warning(
            "pdf_structure_failed", pages=pages, error=str(exc)[:200]
        )
        return PdfStructure(source=SOURCE_NONE, sections=(), gate="failed")


def _extract(doc, page_texts: Sequence[str]) -> PdfStructure:
    pages = len(page_texts)
    tagged = _has_structure_tree(doc)
    has_outline = _has_outline(doc)
    if not tagged and not has_outline:
        return PdfStructure(source=SOURCE_NONE, sections=(), gate="no_signal")

    gate = "no_signal"
    headings = 0
    if tagged:
        structure = _finalize(_tree_headings(doc, page_texts), pages, SOURCE_TREE)
        if structure.source != SOURCE_NONE:
            return structure
        gate, headings = structure.gate, structure.headings

    if has_outline:
        structure = _finalize(_toc_headings(doc), pages, SOURCE_TOC)
        if structure.source != SOURCE_NONE:
            return structure
        gate, headings = structure.gate, structure.headings

    return PdfStructure(source=SOURCE_NONE, sections=(), headings=headings, gate=gate)


def _finalize(
    headings: Sequence[tuple[int, str, int]], pages: int, source: str
) -> PdfStructure:
    kept: list[tuple[int, str, int]] = []
    dropped = 0
    for level, text, page in headings:
        compact = "".join((text or "").split())
        if not MIN_HEADING_CHARS <= len(compact) <= MAX_HEADING_CHARS:
            dropped += 1
            logger.info(
                "pdf_heading_dropped",
                page=page,
                chars=len(compact),
                text=(text or "")[:60],
            )
            continue
        kept.append((max(int(level or 1), 1), (text or "").strip(), page))

    if len(kept) < MIN_HEADINGS:
        return PdfStructure(
            source=SOURCE_NONE, sections=(), headings=len(kept), gate="min_headings"
        )

    titles = [text for _, text, _ in kept]
    if _repeated_heading(titles):
        logger.info(
            "pdf_structure_repeated_heading",
            headings=len(kept),
            most_repeated=max(Counter(titles).values()),
        )
        return PdfStructure(
            source=SOURCE_NONE, sections=(), headings=len(kept), gate="repeated"
        )

    return PdfStructure(
        source=source,
        sections=_build_sections(kept, pages),
        headings=len(kept),
        gate="long_heading" if dropped else "ok",
    )




def _has_structure_tree(doc) -> bool:
    try:
        if (doc.markinfo or {}).get("Marked"):
            return True
    except Exception:  # noqa: BLE001 —— 见 docstring
        pass
    try:
        catalog = doc.pdf_catalog()
        if catalog and doc.xref_get_key(catalog, "StructTreeRoot")[0] == "xref":
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


def _tree_headings(doc, page_texts: Sequence[str]) -> list[tuple[int, str, int]]:
    found: list[tuple[int, str, int]] = []
    for index, text in enumerate(page_texts):
        if not text.strip():
            continue
        try:
            blocks = doc[index].get_text("dict", flags=_TREE_FLAGS).get("blocks") or []
        except Exception as exc:  # noqa: BLE001 —— 坏一页只丢那一页的标题
            logger.warning(
                "pdf_structure_page_failed", page=index + 1, error=str(exc)[:200]
            )
            continue

        roles: list[tuple[int, str]] = []
        _collect_heading_roles(blocks, roles)
        if not roles:
            continue
        if len(roles) > 1:
            logger.info("pdf_multi_heading_page", page=index + 1, headings=len(roles))
        level, title = roles[0]
        found.append((level, title, index + 1))
    return found


def _collect_heading_roles(blocks: Sequence[dict], out: list[tuple[int, str]]) -> None:
    for block in blocks:
        level = _ROLE_LEVEL.get((block.get("std") or "").strip())
        if level is not None:
            text = _leaf_text(block).strip()
            if text:
                out.append((level, text))
            continue
        children = block.get("blocks")
        if children:
            _collect_heading_roles(children, out)


def _leaf_text(block) -> str:
    if block.get("type") == 2:
        return "".join(
            _leaf_text(child) for child in (block.get("blocks") or [])
        )
    return "".join(
        span.get("text") or ""
        for line in (block.get("lines") or [])
        for span in (line.get("spans") or [])
    )




def _has_outline(doc) -> bool:
    try:
        return bool(doc.get_toc(simple=True))
    except Exception:  # noqa: BLE001 —— 见 docstring
        return False


def _toc_headings(doc) -> list[tuple[int, str, int]]:
    entries = doc.get_toc(simple=True)
    pages = len(doc)
    found: list[tuple[int, str, int]] = []
    dropped = 0
    for entry in entries:
        level, title, page = (list(entry) + [None, None, None])[:3]
        title = _TOC_PREFIX.sub("", title or "").strip()
        if (
            not isinstance(page, int)
            or not 1 <= page <= pages
            or not MIN_HEADING_CHARS <= len(title) <= MAX_HEADING_CHARS
        ):
            dropped += 1
            continue
        found.append((max(int(level or 1), 1), title, page))

    if dropped:
        logger.info("pdf_toc_entry_dropped", dropped=dropped, entries=len(entries))
    return found




def _repeated_heading(titles: Sequence[str]) -> bool:
    if len(titles) < 2:
        return False
    most = max(Counter(titles).values())
    return most / len(titles) >= REPEAT_HEADING_RATIO


def _build_sections(
    headings: Sequence[tuple[int, str, int]], pages: int
) -> tuple[PdfSection, ...]:
    stack: list[tuple[int, str]] = []
    page_path: dict[int, str] = {}

    for order in sorted(range(len(headings)), key=lambda i: (headings[i][2], i)):
        level, title, page = headings[order]
        if not 1 <= page <= pages:
            continue
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, title))
        page_path[page] = " > ".join(text for _, text in stack)

    if not page_path:
        return ()

    starts = sorted(page_path)
    sections: list[PdfSection] = []
    if starts[0] > 1:
        sections.append(
            PdfSection(index=0, heading_path="", pages=tuple(range(1, starts[0])))
        )

    for position, page in enumerate(starts):
        end = starts[position + 1] - 1 if position + 1 < len(starts) else pages
        path = page_path[page]
        span = tuple(range(page, end + 1))
        if sections and sections[-1].heading_path == path:
            previous = sections[-1]
            sections[-1] = PdfSection(
                index=previous.index, heading_path=path, pages=previous.pages + span
            )
            continue
        sections.append(
            PdfSection(index=len(sections), heading_path=path, pages=span)
        )

    return tuple(sections)
