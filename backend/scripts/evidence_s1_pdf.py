"""验收证据：无结构 PDF 走 `structure_source=none`，行为不变（除参数）。只读，不写库。

跑的是主仓 `backend/uploads/files` 下的真实上传件，只读打开，不写文件。

**S3 之后这里变过一次**：S1 时代 30 条记录**全部**是 `none`，而 S3 让 18 条走结构树、
1 条走书签（441 页扫描教材）。所以「无结构 PDF 行为不变」这条证据的对象从「全部」
收窄成「仍然是 `none` 的那 11 条」——抽样也只在它们里面抽，否则会拿一份有书签的扫描件
去断言 `structure_source=none`，红得莫名其妙。
"""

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

# 主仓是用户在跑的那份；这里只读它的 uploads，不碰任何写路径
CORPUS = Path(r"E:\code\final-speedrun\backend\uploads\files")

# S3 之后的期望值：30 条记录里 11 条仍无结构（6 条 tagged 但无标题角色 + 5 条未标记）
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

    # S1 的证据对象是「无结构」的那几份：有结构树的文件在 S3 之后不再走 none
    candidates = [item for item in results if item[3].structure_source == SOURCE_NONE]
    if not candidates:
        print("语料里一份无结构 PDF 都没有了，这条证据已经不成立")
        return

    # 抽「每页字符数最少」的那份：它就是最像扫描件的那个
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
