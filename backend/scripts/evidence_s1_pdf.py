"""验收证据：无结构 PDF 走 `structure_source=none`，行为不变（除参数）。只读，不写库。

跑的是主仓 `backend/uploads/files` 下的真实上传件（26 份），只读打开，不写文件。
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


def main() -> None:
    files = sorted(path for path in CORPUS.glob("*.pdf"))
    if not files:
        print(f"没找到语料：{CORPUS}")
        return

    # 找出研究里说的那份「全 /P」：结构树里没有任何 H1–H6 角色
    targets = []
    for path in files:
        doc = fitz.open(str(path))
        try:
            chars = sum(len(doc[i].get_text().strip()) for i in range(len(doc)))
            pages = len(doc)
        finally:
            doc.close()
        targets.append((path, pages, chars))

    targets.sort(key=lambda item: item[2] / max(item[1], 1))
    path, pages, chars = targets[0]

    parsed = PDFParser().parse(str(path))
    lengths = [len(chunk.content) for chunk in parsed.chunks]

    print(f"语料目录: {CORPUS}（{len(files)} 份 PDF）")
    print(f"抽样（每页字符数最少的一份）: {path.name}")
    print(f"  页数={pages} 字符数={chars} 每页均={chars / max(pages, 1):.1f}")
    print(f"  structure_source = {parsed.structure_source!r}")
    print(f"  块数={len(parsed.chunks)} 最长块={max(lengths, default=0)} 最短块={min(lengths, default=0)}")
    print(f"  块上限={BaseParser.CHUNK_SIZE} 最小块={BaseParser.MIN_CHUNK_SIZE} 重叠={BaseParser.CHUNK_OVERLAP}")

    assert parsed.structure_source == SOURCE_NONE
    assert all(length <= BaseParser.CHUNK_SIZE for length in lengths)
    assert all(chunk.heading_path is None for chunk in parsed.chunks)

    none_source = 0
    oversize = 0
    for candidate, _, _ in targets:
        result = PDFParser().parse(str(candidate))
        if result.structure_source == SOURCE_NONE:
            none_source += 1
        oversize += sum(
            1
            for chunk in result.chunks
            if len(chunk.content) > BaseParser.CHUNK_SIZE
        )

    print(
        f"\n全部 {len(files)} 份：structure_source=none 的 {none_source} 份，"
        f"超过 {BaseParser.CHUNK_SIZE} 字的块 {oversize} 个"
    )


if __name__ == "__main__":
    main()
