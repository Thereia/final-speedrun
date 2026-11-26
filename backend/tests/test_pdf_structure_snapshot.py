"""结构树快照回归：`TEXT_COLLECT_STRUCTURE` 没有官方成文说明，只能靠快照钉住。

为什么这份快照是硬要求而不是"最好有"：同一个文件、同一个 flag，PyMuPDF 1.28 与 2.1
给出的标题集合不同（调研只看前 3 页说"没有标题角色"，本机 2.1 全 42 页扫下来有 31 个
`/H1`）。没有快照的话，升级 PyMuPDF 会让节边界静默漂移，而所有用例都还是绿的。

快照里记 `pymupdf` 版本，版本不等就失败：把它变成"一次明确的失败"，而不是"一次没人
发现的漂移"。升级后跑 `backend/scripts/snapshot_pdf_structure.py` 重生成，再人工 diff。
"""

from __future__ import annotations

import json
from pathlib import Path

import pymupdf as fitz
import pytest

from parsers.pdf_structure import _tree_headings, extract_pdf_sections

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parent / "fixtures"
PDF = FIXTURES / "pdf-tagged-deck.pdf"
SNAPSHOT = FIXTURES / "pdf-structure-snapshot.json"

REGENERATE_HINT = (
    f"升级 PyMuPDF 后跑 backend/scripts/snapshot_pdf_structure.py 重生成 "
    f"{SNAPSHOT.name} 并人工 diff"
)


def _snapshot_of(path: Path) -> dict:
    """现跑一遍夹具，得到与快照同形的结构。

    形状（与 `backend/scripts/snapshot_pdf_structure.py` 必须一致）：
    `{"pymupdf", "file", "pages", "headings": [[level, text, page]], "sections": [[index, heading_path, [pages]]]}`
    """
    doc = fitz.open(str(path))
    try:
        pages = len(doc)
        page_texts = [doc[i].get_text() for i in range(pages)]
        headings = _tree_headings(doc, page_texts)
        structure = extract_pdf_sections(doc, page_texts)
    finally:
        doc.close()

    return {
        "pymupdf": fitz.__version__,
        "file": path.name,
        "pages": pages,
        "headings": [[level, text, page] for level, text, page in headings],
        "sections": [
            [section.index, section.heading_path, list(section.pages)]
            for section in structure.sections
        ],
    }


def test_pdf_structure_snapshot_matches_fixture():
    """现跑结果与快照逐项相等：标题的级别、文本、页码，以及节 → 页的划分。"""
    if not PDF.exists():
        pytest.skip(f"缺少测试素材 {PDF}")

    snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    current = _snapshot_of(PDF)

    assert current["pages"] == snapshot["pages"]
    assert current["headings"] == snapshot["headings"]
    assert current["sections"] == snapshot["sections"]


def test_pdf_structure_snapshot_records_pymupdf_version():
    """快照里的 PyMuPDF 版本必须等于当前版本，否则先重生成再谈回归。"""
    if not PDF.exists():
        pytest.skip(f"缺少测试素材 {PDF}")

    snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))

    assert snapshot["pymupdf"] == fitz.__version__, (
        f"快照由 PyMuPDF {snapshot['pymupdf']} 生成，当前是 {fitz.__version__}。"
        + REGENERATE_HINT
    )
