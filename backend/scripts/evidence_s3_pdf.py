"""验收证据（S3）：30 份真实 PDF 的档位 / 节数 / 块数 + 「切点零变化」的逐块比对。只读，不写库。

跑的是主仓 `backend/uploads/files` 下的真实上传件，只读打开，不写任何文件、不调 LLM。

核心承诺是「切块逻辑一行不改」：节只给块贴标签。所以每一份文件都要逐块比
`(content, page_number)` 与改造前的逐页 `_split_text` 结果——**变了就是 bug**，块数变了
也是 bug。这条比「有节了」重要得多：它证明 S3 是纯加法。

用法（在 backend/ 下）：

    python scripts/evidence_s3_pdf.py            # 打印表 + 跑断言
"""

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

import pymupdf as fitz

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from parsers.pdf_parser import PDF_CHUNKER_VERSION, PDFParser  # noqa: E402
from parsers.pdf_structure import extract_pdf_sections  # noqa: E402
from parsers.structure import SOURCE_NONE  # noqa: E402

# 主仓是用户在跑的那份；这里只读它的 uploads，不碰任何写路径
CORPUS = Path(r"E:\code\final-speedrun\backend\uploads\files")

# 无结构的那 6 份（tagged 但一个标题角色都没有 / 未标记的试卷页）：S3 之后必须仍是 none
NONE_FILES = (
    "6c4b6fb6",
    "9942df26",
    "9fe61c8f",
    "9bdc5e8b",
    "a392aaa5",
    "ca4a3926",
)


def today_chunks(path: Path) -> list[tuple[str, int | None]]:
    """改造前的切块结果：逐页 `get_text()` → `_split_text(page_number=页号)`。

    这就是 S3 之前 `PDFParser.parse` 的循环体，一行都没改。
    """
    doc = fitz.open(str(path))
    try:
        return [
            (chunk.content, chunk.page_number)
            for index in range(len(doc))
            for chunk in PDFParser()._split_text(
                doc[index].get_text(), page_number=index + 1
            )
        ]
    finally:
        doc.close()


def facts(path: Path) -> dict:
    doc = fitz.open(str(path))
    try:
        pages = len(doc)
        toc = len(doc.get_toc(simple=True))
        tagged = bool((doc.markinfo or {}).get("Marked"))
        page_texts = [doc[index].get_text() for index in range(pages)]
        structure = extract_pdf_sections(doc, page_texts)
    finally:
        doc.close()

    parsed = PDFParser().parse(str(path))
    return {
        "name": path.name,
        "pages": pages,
        "toc": toc,
        "tagged": tagged,
        "source": parsed.structure_source,
        "gate": structure.gate,
        "headings": structure.headings,
        "sections": structure.sections,
        "chunks": parsed.chunks,
        "chunker_version": parsed.chunker_version,
        "today": today_chunks(path),
    }


def main() -> None:
    files = sorted(CORPUS.glob("*.pdf"))
    if not files:
        print(f"没找到语料：{CORPUS}")
        return

    rows = [facts(path) for path in files]

    print(f"语料: {CORPUS}（{len(files)} 份 PDF）  pymupdf={fitz.__version__}")
    header = (
        f"{'文件':9} {'页':>4} {'书签':>5} {'tag':>4} {'档位':5} {'标题':>4} "
        f"{'节':>4} {'块':>4} {'页/节':>6}  逐块相同"
    )
    print(header)
    print("-" * len(header))
    for row in rows:
        chunks = row["chunks"]
        same = [(chunk.content, chunk.page_number) for chunk in chunks] == row["today"]
        chapters = len(row["sections"]) or 0
        print(
            f"{row['name'][:8]:9} {row['pages']:4} {row['toc']:5} "
            f"{'✔' if row['tagged'] else '✘':>4} {row['source']:5} {row['headings']:4} "
            f"{chapters:4} {len(chunks):4} "
            f"{(row['pages'] / chapters if chapters else 0):6.2f}  "
            f"{'SAME' if same else 'DIFF'}"
        )

    print()
    counts = Counter(row["source"] for row in rows)
    print(f"档位汇总: tree={counts.get('tree', 0)} toc={counts.get('toc', 0)} "
          f"none={counts.get(SOURCE_NONE, 0)}（共 {len(rows)} 条上传记录）")
    print(f"块数合计: 今天 {sum(len(row['today']) for row in rows)}  "
          f"S3 之后 {sum(len(row['chunks']) for row in rows)}")

    by_prefix = {row["name"][:8]: row for row in rows}

    def pick(prefix: str) -> dict:
        row = by_prefix.get(prefix)
        assert row is not None, f"语料里没有 {prefix}"
        return row

    # ---- c：所有文件，块数 / 每块 content / page_number 与今天逐块相等 ----
    for row in rows:
        got = [(chunk.content, chunk.page_number) for chunk in row["chunks"]]
        assert got == row["today"], f"{row['name']} 的切点变了"
        assert row["chunker_version"] == PDF_CHUNKER_VERSION, row["name"]

    # ---- a：57 页课件，结构树，52 节，63 块 ----
    deck = pick("0da9788b")
    assert deck["source"] == "tree", deck["source"]
    assert len(deck["sections"]) == 52, len(deck["sections"])
    assert len(deck["chunks"]) == 63, len(deck["chunks"])
    assert deck["sections"][0].heading_path.split(" > ")[0] == "编译原理与技术"
    assert all(chunk.section_idx is not None for chunk in deck["chunks"])

    # ---- a'：127 页课件，结构树，123 节，146 块 ----
    deck_long = pick("82c04c92")
    assert deck_long["source"] == "tree", deck_long["source"]
    assert len(deck_long["sections"]) == 123, len(deck_long["sections"])
    assert len(deck_long["chunks"]) == 146, len(deck_long["chunks"])

    # ---- a''：441 页扫描教材，只有书签，落到 toc ----
    scan = pick("d5e39008")
    assert scan["source"] == "toc", scan["source"]
    assert len(scan["sections"]) == 183, len(scan["sections"])
    assert scan["headings"] == 245, scan["headings"]
    assert len(scan["chunks"]) == 23, len(scan["chunks"])
    page_107 = [chunk for chunk in scan["chunks"] if chunk.page_number == 107]
    assert page_107 and "4.2.3" in (page_107[0].heading_path or ""), page_107[:1]
    tail = [chunk for chunk in scan["chunks"] if (chunk.page_number or 0) >= 434]
    assert tail and all(chunk.heading_path == "封底" for chunk in tail), tail

    # ---- b'：42 页 tagged 课件，31 个 /H1，第 1–6 页归第 0 节 ----
    deck_42 = pick("691a521c")
    assert deck_42["source"] == "tree", deck_42["source"]
    assert deck_42["headings"] == 31, deck_42["headings"]
    assert len(deck_42["sections"]) == 30, len(deck_42["sections"])
    front = [
        chunk for chunk in deck_42["chunks"] if (chunk.page_number or 0) <= 6
    ]
    assert front and all(chunk.section_idx == 0 for chunk in front), front[:2]
    assert all(chunk.heading_path is None for chunk in front), front[:2]
    back = [chunk for chunk in deck_42["chunks"] if (chunk.page_number or 0) >= 7]
    assert back and all(chunk.heading_path for chunk in back), back[:2]

    # ---- b：真·无结构文件仍是 none，且块与今天逐块相等 ----
    for prefix in NONE_FILES:
        row = pick(prefix)
        assert row["source"] == SOURCE_NONE, (prefix, row["source"])
        assert all(chunk.section_idx is None for chunk in row["chunks"]), prefix
        assert all(chunk.heading_path is None for chunk in row["chunks"]), prefix

    # ---- 每一块的页必须落在它那一节的页集合里（块不跨节） ----
    for row in rows:
        if not row["sections"]:
            continue
        pages_by_section = {
            section.index: set(section.pages) for section in row["sections"]
        }
        for chunk in row["chunks"]:
            assert chunk.page_number in pages_by_section[chunk.section_idx], (
                row["name"],
                chunk.section_idx,
                chunk.page_number,
            )
        covered = sorted(
            page for section in row["sections"] for page in section.pages
        )
        assert covered == list(range(1, row["pages"] + 1)), row["name"]

    print("\n断言全绿：a / a' / a'' / b / b' / c 与「块不跨节 + 节盖满全部页」")


if __name__ == "__main__":
    main()
