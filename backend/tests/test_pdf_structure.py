
from __future__ import annotations

from pathlib import Path

import pytest
import structlog
from docx import Document

from parsers.pdf_structure import (
    _build_sections,
    _toc_headings,
    _tree_headings,
    extract_pdf_sections,
)

from parsers.structure import (
    MAX_HEADING_CHARS,
    SOURCE_NONE,
    SOURCE_TOC,
    SOURCE_TREE,
    extract_docx_sections,
)

pytestmark = pytest.mark.unit




class _FakePage:

    def __init__(self, text: str, headings: list[tuple[int, str]] | None = None,
                 error: Exception | None = None):
        self._text = text
        self._headings = headings or []
        self._error = error

    def get_text(self, *args, **kwargs):
        if self._error is not None:
            raise self._error
        if kwargs.get("flags") is None and not args:
            return self._text
        return {"blocks": [_tree_block(text, role=f"H{level}")
                           for level, text in self._headings]}


class _FakeDoc:

    def __init__(self, pages: int, toc=(), page_texts=None, headings=None,
                 failing_page: int | None = None):
        self._pages = pages
        self._toc = [list(item) for item in toc]
        self._page_texts = list(page_texts) if page_texts is not None else ["正文"] * pages
        self._headings = headings or {}
        self._failing_page = failing_page

    def __len__(self) -> int:
        return self._pages

    def __getitem__(self, index: int):
        error = RuntimeError("坏的 dict") if index == self._failing_page else None
        return _FakePage(
            self._page_texts[index],
            self._headings.get(index + 1),
            error=error,
        )

    def get_toc(self, simple: bool = True):
        return [list(item) for item in self._toc]

    @property
    def markinfo(self):
        return {"Marked": True}


def _tree_block(text: str, role: str = "H1") -> dict:
    return {
        "type": 2,
        "std": role,
        "raw": role,
        "number": 8,
        "blocks": [
            {
                "type": 2,
                "std": "Span",
                "blocks": [
                    {
                        "type": 0,
                        "lines": [{"spans": [{"text": text}]}],
                    }
                ],
            }
        ],
    }


_UNSET = object()


def _patch_finders(monkeypatch, *, tree=_UNSET, toc=_UNSET, tagged=True, outline=False):
    monkeypatch.setattr("parsers.pdf_structure._has_structure_tree", lambda doc: tagged)
    monkeypatch.setattr("parsers.pdf_structure._has_outline", lambda doc: outline)
    if tree is not _UNSET:
        monkeypatch.setattr(
            "parsers.pdf_structure._tree_headings",
            tree if callable(tree) else (lambda doc, texts: tree),
        )
    if toc is not _UNSET:
        monkeypatch.setattr(
            "parsers.pdf_structure._toc_headings",
            toc if callable(toc) else (lambda doc: toc),
        )




def test_sections_partition_all_pages(monkeypatch):
    headings = [(1, "第1章", 2), (2, "1.1", 5), (1, "第2章", 7)]
    _patch_finders(monkeypatch, tree=headings, outline=False)

    structure = extract_pdf_sections(_FakeDoc(9), ["正文"] * 9)

    assert structure.source == SOURCE_TREE
    assert [section.index for section in structure.sections] == list(range(4))
    covered = [page for section in structure.sections for page in section.pages]
    assert covered == list(range(1, 10)), "节必须不重不漏地盖住全部页"
    assert all(section.pages == tuple(sorted(section.pages)) for section in structure.sections)


def test_front_matter_becomes_section_zero(monkeypatch):
    _patch_finders(monkeypatch, tree=[(1, "第1章", 5), (1, "第2章", 6), (1, "第3章", 7)], outline=False)

    structure = extract_pdf_sections(_FakeDoc(8), ["正文"] * 8)

    assert structure.sections[0].heading_path == ""
    assert structure.sections[0].pages == (1, 2, 3, 4)
    assert all(section.heading_path for section in structure.sections[1:])


def test_adjacent_same_title_pages_merge(monkeypatch):
    headings = [
        (1, "第1章 引言", 1),
        (1, "第1章 引言", 2),
        (1, "第2章 进程", 3),
        (1, "第3章 内存", 4),
        (1, "第4章 文件系统", 5),
    ]
    _patch_finders(monkeypatch, tree=headings, outline=False)

    structure = extract_pdf_sections(_FakeDoc(5), ["正文"] * 5)

    assert len(structure.sections) == 4
    assert structure.sections[0].heading_path == "第1章 引言"
    assert structure.sections[0].pages == (1, 2), "同名相邻页没有合并成一节"


def test_non_adjacent_same_title_does_not_merge(monkeypatch):
    headings = [
        (1, "本章小结", 1),
        (1, "第2章 进程", 2),
        (1, "第3章 内存", 3),
        (1, "本章小结", 4),
        (1, "第5章 文件系统", 5),
    ]
    _patch_finders(monkeypatch, tree=headings, outline=False)

    structure = extract_pdf_sections(_FakeDoc(5), ["正文"] * 5)

    assert [section.heading_path for section in structure.sections] == [
        "本章小结",
        "第2章 进程",
        "第3章 内存",
        "本章小结",
        "第5章 文件系统",
    ]
    assert [section.pages for section in structure.sections] == [
        (1,),
        (2,),
        (3,),
        (4,),
        (5,),
    ]


def test_heading_path_stack(monkeypatch):
    headings = [(1, "第1章", 1), (2, "1.1", 2), (3, "1.1.1", 3), (2, "1.2", 4)]
    _patch_finders(monkeypatch, tree=headings, outline=False)

    structure = extract_pdf_sections(_FakeDoc(4), ["正文"] * 4)

    assert [section.heading_path for section in structure.sections] == [
        "第1章",
        "第1章 > 1.1",
        "第1章 > 1.1 > 1.1.1",
        "第1章 > 1.2",
    ]




def test_toc_export_prefix_is_stripped():
    doc = _FakeDoc(
        20,
        toc=[
            [1, "Slide 12: 词法分析", 12],
            [1, "Chapter 2: Operating-System Structures", 13],
            [1, "幻灯片 3：词法分析程序", 14],
        ],
    )

    headings = _toc_headings(doc)

    assert [text for _, text, _ in headings] == [
        "词法分析",
        "Chapter 2: Operating-System Structures",
        "词法分析程序",
    ]
    assert [page for _, _, page in headings] == [12, 13, 14]


def test_toc_out_of_range_page_is_dropped():
    doc = _FakeDoc(
        10,
        toc=[[1, "封面", 0], [1, "越界", 11], [1, "第三章", 5], [1, "   ", 6]],
    )

    with structlog.testing.capture_logs() as logs:
        headings = _toc_headings(doc)

    assert headings == [(1, "第三章", 5)]
    dropped = [entry for entry in logs if entry["event"] == "pdf_toc_entry_dropped"]
    assert dropped and dropped[0]["dropped"] == 3


def test_toc_shared_page_keeps_last_entry(monkeypatch):
    doc = _FakeDoc(4, toc=[[1, "第1章", 1], [2, "1.1", 1], [3, "1.1.1", 1]])
    _patch_finders(monkeypatch, tagged=False, outline=True)

    structure = extract_pdf_sections(doc, ["正文"] * 4)

    assert structure.source == SOURCE_TOC
    assert len(structure.sections) == 1
    assert structure.sections[0].heading_path == "第1章 > 1.1 > 1.1.1"




def test_gate_min_headings_pdf(monkeypatch):
    _patch_finders(monkeypatch, tree=[(1, "第1章", 1), (1, "第2章", 2)], outline=False)

    structure = extract_pdf_sections(_FakeDoc(3), ["正文"] * 3)

    assert structure.source == SOURCE_NONE
    assert structure.sections == ()
    assert structure.gate == "min_headings"


def test_gate_long_heading_pdf(monkeypatch):
    long_title = "这一段被误标成了标题，" + "填充" * 60
    assert len(long_title) > MAX_HEADING_CHARS
    headings = [
        (1, "第1章 引言", 1),
        (1, long_title, 2),
        (1, "第2章 词法分析", 3),
        (1, "第3章 语法分析", 4),
    ]
    _patch_finders(monkeypatch, tree=headings, outline=False)

    structure = extract_pdf_sections(_FakeDoc(5), ["正文"] * 5)

    assert structure.source == SOURCE_TREE
    assert structure.gate == "long_heading"
    assert long_title not in [section.heading_path for section in structure.sections]
    assert structure.sections[0].pages == (1, 2)


def test_gate_repeated_heading_pdf(monkeypatch):
    headings = [(1, "操作系统 2024 秋", page) for page in range(1, 5)]
    headings += [(1, "第2章 进程", 5), (1, "第3章 内存", 6)]
    _patch_finders(monkeypatch, tree=headings, outline=False)

    structure = extract_pdf_sections(_FakeDoc(6), ["正文"] * 6)

    assert structure.source == SOURCE_NONE
    assert structure.sections == ()
    assert structure.gate == "repeated"


def test_tree_wins_over_toc(monkeypatch):
    _patch_finders(
        monkeypatch,
        tree=[(1, "树的第1章", 1), (1, "树的第2章", 2), (1, "树的第3章", 3)],
        toc=[(1, "书签的第1章", 1), (1, "书签的第2章", 2), (1, "书签的第3章", 3)],
        outline=True,
    )

    structure = extract_pdf_sections(_FakeDoc(3), ["正文"] * 3)

    assert structure.source == SOURCE_TREE
    assert [section.heading_path for section in structure.sections][0] == "树的第1章"


def test_tree_skipped_when_not_tagged_and_no_toc(monkeypatch):
    calls: list[int] = []

    def spy(doc, page_texts):
        calls.append(len(page_texts))
        return []

    _patch_finders(monkeypatch, tree=spy, tagged=False, outline=False)

    structure = extract_pdf_sections(_FakeDoc(5), ["正文"] * 5)

    assert structure.source == SOURCE_NONE
    assert structure.gate == "no_signal"
    assert calls == [], "未标记且无书签时不该跑结构树解析"


def test_structure_failure_falls_back_to_none(monkeypatch):

    def boom(doc, page_texts):
        raise RuntimeError("坏的 RoleMap")

    _patch_finders(monkeypatch, tree=boom, tagged=True, outline=False)

    with structlog.testing.capture_logs() as logs:
        structure = extract_pdf_sections(_FakeDoc(3), ["正文"] * 3)

    assert structure.source == SOURCE_NONE
    assert structure.gate == "failed"
    assert [entry["event"] for entry in logs] == ["pdf_structure_failed"]


def test_page_level_failure_keeps_other_headings():
    headings = {1: [(1, "第1章",)], 2: [(1, "第2章",)], 4: [(1, "第3章",)]}
    doc = _FakeDoc(
        5,
        page_texts=["正文"] * 5,
        headings=headings,
        failing_page=2,
    )

    with structlog.testing.capture_logs() as logs:
        found = _tree_headings(doc, doc._page_texts)

    assert [page for _, _, page in found] == [1, 2, 4]
    failed = [entry for entry in logs if entry["event"] == "pdf_structure_page_failed"]
    assert [entry["page"] for entry in failed] == [3]


def test_repeated_heading_gate_matches_docx(monkeypatch, tmp_path):
    titles = ["操作系统 2024 秋季学期"] * 5 + ["参考书目"]

    docx_path = Path(tmp_path) / "header.docx"
    doc = Document()
    for title in titles:
        doc.add_heading(title, level=1)
        doc.add_paragraph("一句话正文。")
    doc.save(str(docx_path))

    docx_structure = extract_docx_sections(str(docx_path))
    _patch_finders(
        monkeypatch,
        tree=[(1, title, page) for page, title in enumerate(titles, 1)],
        outline=False,
    )
    pdf_structure = extract_pdf_sections(_FakeDoc(len(titles)), ["正文"] * len(titles))

    assert docx_structure.source == SOURCE_NONE
    assert pdf_structure.source == SOURCE_NONE




def test_build_sections_drops_nothing_when_first_heading_is_on_page_one():
    sections = _build_sections([(1, "第1章", 1), (1, "第2章", 2)], 2)

    assert len(sections) == 2
    assert sections[0].pages == (1,)
