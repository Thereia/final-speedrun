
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
    if not PDF.exists():
        pytest.skip(f"缺少测试素材 {PDF}")

    snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    current = _snapshot_of(PDF)

    assert current["pages"] == snapshot["pages"]
    assert current["headings"] == snapshot["headings"]
    assert current["sections"] == snapshot["sections"]


def test_pdf_structure_snapshot_records_pymupdf_version():
    if not PDF.exists():
        pytest.skip(f"缺少测试素材 {PDF}")

    snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))

    assert snapshot["pymupdf"] == fitz.__version__, (
        f"快照由 PyMuPDF {snapshot['pymupdf']} 生成，当前是 {fitz.__version__}。"
        + REGENERATE_HINT
    )
