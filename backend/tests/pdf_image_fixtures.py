"""S2 页图的测试夹具：用 pymupdf 现造 PDF 页。

现有 `tests/fixtures` 里没有本单要覆盖的形态（整页位图 / 页内小图 / 纯矢量图 /
88 页同背景 / 内嵌图），所以这里按形态造最小的 PDF：一页 600×400pt，图与文字都
按面积算好，阈值才有意义。

**内嵌图（xref=0）只能手写内容流**：`insert_image` 永远产生带 xref 的 XObject，
而 WPS 导出的课件全是 `BI … ID … EI` 的内嵌图——去重键走 digest 的那条路径只能
这样造出来（放开它就等于不测 `digest.hex()`）。
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

import pymupdf as fitz

PAGE_WIDTH = 600.0
PAGE_HEIGHT = 400.0
PAGE_AREA = PAGE_WIDTH * PAGE_HEIGHT

# 一页占 1% 就是 2400pt²，测试里按这个数选图的大小
ONE_PERCENT_AREA = PAGE_AREA * 0.01


def solid_png(width: int, height: int, color=(40, 80, 160)) -> bytes:
    """一张纯色 PNG（当位图源用）。

    手写 PNG 而不是 `Pixmap.set_rect`：后者在 2048×1365 上要 3.4 秒（逐像素填色走
    的是慢路径），而这里 zlib 压一行重复数据只要 10 毫秒。测试夹具不该比被测代码还慢。
    """

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + tag
            + payload
            + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
        )

    row = b"\x00" + bytes(color) * width
    payload = zlib.compress(row * height, 6)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", payload)
        + chunk(b"IEND", b"")
    )


def write_text(page, chars: int) -> None:
    """写一段**正好 chars 个字符**的英文正文（用 ASCII，不依赖中日韩字体）。"""
    line = "the quick brown fox jumps over the lazy dog "
    page.insert_text((20, 24), (line * (chars // len(line) + 1))[:chars], fontsize=7)


def build(path: Path, build_pages) -> Path:
    """建一份 PDF：`build_pages(doc)` 里自己 new_page。"""
    doc = fitz.open()
    try:
        build_pages(doc)
        doc.save(str(path))
    finally:
        doc.close()
    return path


def bitmap_pdf(
    path: Path,
    *,
    pages: int = 1,
    source: tuple[int, int] = (2048, 1365),
    cover: float = 1.0,
    text_chars: int = 120,
    same_image: bool = True,
) -> Path:
    """每页一张位图，覆盖 cover 比例的页面积（1.0 = 整页位图，0.2 = 位图区）。

    `same_image=False` 时每页换一种颜色，避免被「同键 ≥30% 页」当成背景丢掉。
    """

    def build_pages(doc):
        for index in range(pages):
            page = doc.new_page(width=PAGE_WIDTH, height=PAGE_HEIGHT)
            color = (40, 80, 160) if same_image else (40 + index * 7 % 200, 80, 160)
            width = PAGE_WIDTH * cover
            height = PAGE_HEIGHT * cover
            rect = fitz.Rect(0, 0, width, height)
            page.insert_image(rect, stream=solid_png(*source, color=color))
            write_text(page, text_chars)

    return build(path, build_pages)


def icon_pdf(path: Path, *, text_chars: int = 120) -> Path:
    """一个 0.5% 页面积的小图标（装饰），应被规则二丢掉。"""
    rect = fitz.Rect(10, 10, 10 + 60, 10 + 20)  # 1200pt² = 0.5%

    def build_pages(doc):
        page = doc.new_page(width=PAGE_WIDTH, height=PAGE_HEIGHT)
        page.insert_image(rect, stream=solid_png(24, 8))
        write_text(page, text_chars)

    return build(path, build_pages)


def _draw_figure(page, rect: fitz.Rect, rows: int = 4) -> None:
    """画一个矢量示意图：外框 + 几条内线（落在一个簇里）。"""
    page.draw_rect(rect, color=(0, 0, 0), width=1)
    for row in range(1, rows + 1):
        y = rect.y0 + rect.height * row / (rows + 1)
        page.draw_line((rect.x0 + 4, y), (rect.x1 - 4, y), color=(0, 0, 0), width=0.8)


def vector_figure_pdf(path: Path, *, text_chars: int = 120) -> Path:
    """一页里一个矢量示意图（占 ~20% 页面积）+ 正文：走路线 C。"""

    def build_pages(doc):
        page = doc.new_page(width=PAGE_WIDTH, height=PAGE_HEIGHT)
        _draw_figure(page, fitz.Rect(120, 120, 480, 260))  # 360×140 = 21% 页面积
        write_text(page, text_chars)

    return build(path, build_pages)


def vector_page_pdf(path: Path, *, text_chars: int = 10) -> Path:
    """整页铺满矢量块（union > 60%）、正文很短：路线 A'（整页渲染一张）。"""

    def build_pages(doc):
        page = doc.new_page(width=PAGE_WIDTH, height=PAGE_HEIGHT)
        # 4×3 个互不相邻的方块（间隔 8pt > 聚类容差 3pt），并集铺满整页
        for row in range(3):
            for column in range(4):
                x = 12 + column * 148
                y = 12 + row * 132
                page.draw_rect(
                    fitz.Rect(x, y, x + 140, y + 120), color=(0, 0, 0), width=1
                )
        write_text(page, text_chars)

    return build(path, build_pages)


def vector_cluster_pdf(path: Path, *, clusters: int, text_chars: int) -> Path:
    """一页里 clusters 个各自 ≥1% 的矢量簇（每簇面积 1.5% 页面积）。

    用来测两个方向：一页最多 12 张（簇上限），以及「大图被拆成多簇 + 有正文」时
    仍然产出路线 C 的图。
    """
    # 60×60 = 3600pt² = 1.5% 页面积，间隔 10pt 保证各自成簇
    side = 6
    step = 68

    def build_pages(doc):
        page = doc.new_page(width=PAGE_WIDTH, height=PAGE_HEIGHT)
        placed = 0
        row = 0
        while placed < clusters:
            for column in range(side):
                if placed >= clusters:
                    break
                x = 12 + column * step
                y = 12 + row * step
                _draw_figure(page, fitz.Rect(x, y, x + 60, y + 60), rows=2)
                placed += 1
            row += 1
        write_text(page, text_chars)

    return build(path, build_pages)


def color_block_pdf(path: Path, *, text_chars: int) -> Path:
    """一个铺满 85% 页面积的矢量色块 + 正文：有正文的整页单簇 = 背景板，应被丢。"""

    def build_pages(doc):
        page = doc.new_page(width=PAGE_WIDTH, height=PAGE_HEIGHT)
        page.draw_rect(
            fitz.Rect(10, 10, 590, 350), fill=(0.9, 0.9, 0.2), color=(0, 0, 0), width=1
        )
        write_text(page, text_chars)

    return build(path, build_pages)


def vector_hatched_page_pdf(path: Path, *, text_chars: int = 10) -> Path:
    """整页由**很多条 <1% 的细线**拼成（像一张铺满页的网格图），正文很短。

    这是「先判整页、再剔小簇」与「先剔小簇、再判整页」唯一会分叉的形态：
    每条线只占 0.8% 页面积（23% 页宽、0.08pt 高 → 按矩形算也有 0.2%），单看全不够 1%，
    但它们并起来铺满整页。顺序写反 → 一条都不剩 → 0 张；顺序写对 → 路线 A' 一张整页图。
    """

    def build_pages(doc):
        page = doc.new_page(width=PAGE_WIDTH, height=PAGE_HEIGHT)
        # 40 条 576×4pt 的细条（每条 2304pt² = 0.96% 页面积，差一点到 1%），
        # 间距 9pt > 聚类容差 3pt，所以是 40 个各自不足 1% 的簇
        for index in range(40):
            y = 8 + index * 9
            page.draw_rect(
                fitz.Rect(12, y, 588, y + 4), fill=(0.8, 0.8, 0.8), width=0
            )
        write_text(page, text_chars)

    return build(path, build_pages)


def mosaic_pdf(path: Path, *, text_chars: int, noise: int = 20) -> Path:
    """铺满页的「大图」= 12 块各 7% 的方块 + 20 个 0.3% 的小标记，正文很长。

    这条形态回答评审的一条验收：大图被拆成很多簇、这一页还有 >50 字正文时，
    **路线 C 的图仍然要出来**。小标记（<1%）按 §5.1 b) 丢掉，12 块大图必须留下；
    整页 union 84% 但不能因为「有正文」就把整页吞成一张图。
    """

    def build_pages(doc):
        page = doc.new_page(width=PAGE_WIDTH, height=PAGE_HEIGHT)
        for row in range(3):
            for column in range(4):
                x = 12 + column * 148
                y = 12 + row * 132
                page.draw_rect(
                    fitz.Rect(x, y, x + 140, y + 120), color=(0, 0, 0), width=1
                )
        # 小标记：14×14 = 196pt² = 0.08% 页面积，散在方块之间
        for index in range(noise):
            x = 20 + (index % 10) * 58
            y = 390 + (index // 10) * 0
            page.draw_rect(fitz.Rect(x, 380, x + 14, 394), color=(0, 0, 0), width=1)
        write_text(page, text_chars)

    return build(path, build_pages)


def inline_image_pdf(path: Path, *, pages: int = 1, same_image: bool = True) -> Path:
    """内嵌图（`BI … ID … EI`，xref=0）：去重键只能走 digest 的那条路径。

    `get_images()` 对这类图返回 0 条，`get_image_info(xrefs=True)` 才给 digest。
    """
    width, height = 8, 6
    raw = bytearray()
    for row in range(height):
        for column in range(width):
            raw += bytes((column * 30 % 256, row * 40 % 256, 180))

    def stream(tint: int) -> bytes:
        body = bytes(bytearray((value + tint) % 256 for value in raw))
        return (
            b"q\n300 0 0 200 20 20 cm\nBI\n/W 8\n/H 6\n/CS /RGB\n/BPC 8\nID\n"
            + body
            + b"\nEI\nQ\n"
        )

    def build_pages(doc):
        for index in range(pages):
            page = doc.new_page(width=PAGE_WIDTH, height=PAGE_HEIGHT)
            content = doc.get_new_xref()
            doc.update_object(content, "<<>>")
            doc.update_stream(content, stream(0 if same_image else index * 10))
            page.set_contents(content)
            write_text(page, 120)

    return build(path, build_pages)
