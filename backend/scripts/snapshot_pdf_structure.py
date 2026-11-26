"""重生成 PDF 结构树快照（`tests/fixtures/pdf-structure-snapshot.json`）。

什么时候跑：只有在**有意**升级 PyMuPDF 之后。`TEXT_COLLECT_STRUCTURE` 没有官方成文
说明，升级可能让标题集合变化；快照用例会先红（版本号不等），重生成之后必须人工 diff
一次 `headings` / `sections`，确认变化是"想要的"而不是"悄悄错的"。

用法（在 backend/ 下）：

    python scripts/snapshot_pdf_structure.py            # 写回默认路径
    python scripts/snapshot_pdf_structure.py --print    # 只打印，不落盘

快照形状与 `tests/test_pdf_structure_snapshot.py::_snapshot_of` 必须一致（改了这边要
同步那边，否则重生成出来的文件会被用例判成不一致而红——这是刻意的，宁可响一声）。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pymupdf as fitz

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from parsers.pdf_structure import _tree_headings, extract_pdf_sections  # noqa: E402

DEFAULT_PDF = BACKEND_ROOT / "tests" / "fixtures" / "pdf-tagged-deck.pdf"
DEFAULT_OUT = BACKEND_ROOT / "tests" / "fixtures" / "pdf-structure-snapshot.json"


def snapshot_of(path: Path) -> dict:
    doc = fitz.open(str(path))
    try:
        pages = len(doc)
        page_texts = [doc[index].get_text() for index in range(pages)]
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


def main() -> None:
    parser = argparse.ArgumentParser(description="重生成 PDF 结构树快照")
    parser.add_argument("--pdf", default=str(DEFAULT_PDF))
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--print", action="store_true", help="只打印，不落盘")
    args = parser.parse_args()

    path = Path(args.pdf)
    if not path.exists():
        print(f"没找到夹具：{path}")
        raise SystemExit(1)

    snapshot = snapshot_of(path)
    text = json.dumps(snapshot, ensure_ascii=False, indent=1) + "\n"

    print(f"pymupdf={snapshot['pymupdf']} pages={snapshot['pages']}")
    print(f"headings={len(snapshot['headings'])} sections={len(snapshot['sections'])}")
    for index, heading_path, pages in snapshot["sections"]:
        print(f"  [{index}] {pages[0]}..{pages[-1]}  {heading_path}")

    if args.print:
        print(text)
        return

    out = Path(args.out)
    out.write_text(text, encoding="utf-8")
    print(f"written {out}")


if __name__ == "__main__":
    main()
