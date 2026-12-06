
from __future__ import annotations

import sys
from pathlib import Path

import pymupdf as fitz

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from parsers.base import BaseParser  # noqa: E402
from parsers.pdf_parser import PDFParser  # noqa: E402
from parsers.structure import SOURCE_NONE  # noqa: E402

CORPUS = Path(r"E:\code\final-speedrun\backend\uploads\files")

EXPECTED_NONE = 11


def main() -> None:
    files = sorted(path for path in CORPUS.glob("*.pdf"))
    if not files:
        print(f"没找到语料：{CORPUS}")
        return

    results = []
    for path in files:
        doc = fitz.open(str(path))
        try:
            pages = len(doc)
            chars = sum(len(doc[i].get_text().strip()) for i in range(pages))
        finally:
            doc.close()
        results.append((path, pages, chars, PDFParser().parse(str(path))))

    candidates = [item for item in results if item[3].structure_source == SOURCE_NONE]
    if not candidates:
        print("语料里一份无结构 PDF 都没有了，这条证据已经不成立")
        return

    path, pages, chars, parsed = min(candidates, key=lambda item: item[2] / max(item[1], 1))
    lengths = [len(chunk.content) for chunk in parsed.chunks]

    print(f"语料目录: {CORPUS}（{len(files)} 份 PDF，其中 {len(candidates)} 份无结构）")
    print(f"抽样（无结构的里面每页字符数最少的一份）: {path.name}")
    print(f"  页数={pages} 字符数={chars} 每页均={chars / max(pages, 1):.1f}")
    print(f"  structure_source = {parsed.structure_source!r}")
    print(f"  块数={len(parsed.chunks)} 最长块={max(lengths, default=0)} 最短块={min(lengths, default=0)}")
    print(f"  块上限={BaseParser.CHUNK_SIZE} 最小块={BaseParser.MIN_CHUNK_SIZE} 重叠={BaseParser.CHUNK_OVERLAP}")

    assert parsed.structure_source == SOURCE_NONE
    assert all(length <= BaseParser.CHUNK_SIZE for length in lengths)
    assert all(chunk.heading_path is None for chunk in parsed.chunks)
    assert all(chunk.section_idx is None for chunk in parsed.chunks)

    oversize = sum(
        1 for _, _, _, result in results
        for chunk in result.chunks
        if len(chunk.content) > BaseParser.CHUNK_SIZE
    )
    print(
        f"\n全部 {len(files)} 份：structure_source=none 的 {len(candidates)} 份，"
        f"超过 {BaseParser.CHUNK_SIZE} 字的块 {oversize} 个"
    )
    assert len(candidates) == EXPECTED_NONE, (
        f"无结构的记录数变了：{len(candidates)}，S3 定的是 {EXPECTED_NONE}。"
        "语料新增/删除文件时改这个常量，别默默放宽断言。"
    )
    assert oversize == 0, f"有 {oversize} 个块超过 CHUNK_SIZE"


if __name__ == "__main__":
    main()
