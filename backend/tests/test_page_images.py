"""S2 页图：抽图纯函数、三条路线、两条过滤与失败降级（不连库）。

这组用例钉住施工单 `docs/archive/spec-s2-page-images.md` §5.1 / §6 / §7 / §9 的判据。
每条断言都对着一个会被踩的坑：

* 矢量图不能被跳过（Chapter 03 那类课件一张位图都没有）；
* 同键 ≥30% 页的背景必须整批丢（ch9 的 88/88）；
* 缩略到长边 512 且不放大（教材 86MB → 10MB）；
* 单页/单张失败只丢那一处，不拖垮整份；
* 整页图用**所有簇的 union** 判，且**先判整页再剔小簇**；
* `text_len` 是字符数不是词数；一页最多 12 个矢量簇。
"""

from __future__ import annotations

import pymupdf as fitz
import pytest

import parsers.pdf_images as pdf_images
import parsers.pdf_parser as pdf_parser
from parsers.pdf_images import (
    IMAGE_EXTRACTION_VERSION,
    MAX_LONG_EDGE_PX,
    MAX_VECTOR_IMAGES,
    SOURCE_BITMAP_REGION,
    SOURCE_PAGE_BITMAP,
    SOURCE_VECTOR_REGION,
    extract_page_images,
)
from parsers.pdf_parser import PDFParser

from pdf_image_fixtures import (
    PAGE_HEIGHT,
    PAGE_WIDTH,
    bitmap_pdf,
    color_block_pdf,
    icon_pdf,
    mosaic_pdf,
    inline_image_pdf,
    vector_cluster_pdf,
    vector_figure_pdf,
    vector_hatched_page_pdf,
    vector_page_pdf,
)

pytestmark = pytest.mark.unit


def images_of(path) -> list:
    doc = fitz.open(str(path))
    try:
        return extract_page_images(doc)
    finally:
        doc.close()


# --------------------------------------------------------------------------
# 1. 位图两条路线（A 整页位图 / B 位图区）与缩略
# --------------------------------------------------------------------------


def test_whole_page_bitmap_is_stored_as_original_bytes(tmp_path):
    """源像素 ≤512 且拿得到 xref：原字节直存，扩展名跟着源（PNG 不重编码）。"""
    path = bitmap_pdf(tmp_path / "whole.pdf", source=(200, 133), cover=1.0)

    images = images_of(path)

    assert len(images) == 1
    image = images[0]
    assert image.source == SOURCE_PAGE_BITMAP
    assert (image.width, image.height) == (200, 133)
    assert (image.source_width, image.source_height) == (200, 133)
    assert image.ext == "png"
    assert image.filename == "1-0.png"


def test_large_bitmap_is_downscaled_to_512_long_edge(tmp_path):
    """2048×1365 的扫描页渲染到长边 512，扩展名是 jpg，且不放大。"""
    path = bitmap_pdf(tmp_path / "scan.pdf", source=(2048, 1365), cover=1.0)

    images = images_of(path)

    assert len(images) == 1
    image = images[0]
    assert image.ext == "jpg"
    # zoom = 512/600 是无限小数，MuPDF 取整后可能是 512 或 513；不能更长
    assert image.width in (MAX_LONG_EDGE_PX, MAX_LONG_EDGE_PX + 1)
    assert (image.source_width, image.source_height) == (2048, 1365)
    # 版面是 600×400pt，长边缩到 512 → 512×341
    assert image.height == pytest.approx(341, abs=1)


def test_smaller_bitmap_region_is_not_upscaled(tmp_path):
    """源像素比 512 小（300×200）且覆盖 20% 页：走渲染但保持源分辨率，不放大。"""
    path = bitmap_pdf(tmp_path / "region.pdf", source=(300, 200), cover=0.2)

    images = images_of(path)

    assert len(images) == 1
    image = images[0]
    assert image.source == SOURCE_BITMAP_REGION
    assert image.ext == "png"  # 300 ≤ 512 → 直存，不渲染
    assert (image.width, image.height) == (300, 200)


def test_icon_below_one_percent_is_dropped(tmp_path):
    """规则二：0.5% 页面积的小图标是装饰，拿到像素之前就丢。"""
    assert images_of(icon_pdf(tmp_path / "icon.pdf")) == []


# --------------------------------------------------------------------------
# 2. 规则一：同一张图出现在 ≥30% 的页
# --------------------------------------------------------------------------


def test_repeated_background_is_dropped(tmp_path):
    """10 页同一个整页背景（同 xref）→ 10/10 ≥ 30%，整批丢弃。"""
    path = bitmap_pdf(tmp_path / "background.pdf", pages=10, cover=1.0)

    assert images_of(path) == []


def test_distinct_bitmaps_on_each_page_are_kept(tmp_path):
    """三页三张不同的图（3/3 页各一次，但键不同）→ 一张都不丢。"""
    path = bitmap_pdf(tmp_path / "distinct.pdf", pages=3, same_image=False)

    images = images_of(path)

    assert [image.page_number for image in images] == [1, 2, 3]
    assert all(image.source == SOURCE_PAGE_BITMAP for image in images)


def test_two_page_file_is_not_treated_as_background(tmp_path):
    """反例保护：2 页文件里各不相同的图不能被判成背景（1/2=50% 但页数 <2 份重复）。"""
    path = bitmap_pdf(tmp_path / "two.pdf", pages=2, same_image=False)

    assert len(images_of(path)) == 2


# --------------------------------------------------------------------------
# 3. 矢量路线（A' 整页 / C 图区）与五步判定的顺序
# --------------------------------------------------------------------------


def test_vector_figure_is_extracted(tmp_path):
    """Chapter 03 那类页：0 位图、一张矢量示意图 → 必须产出图（路线 C）。"""
    path = vector_figure_pdf(tmp_path / "vector.pdf")

    images = images_of(path)

    assert len(images) == 1
    image = images[0]
    assert image.source == SOURCE_VECTOR_REGION
    assert image.ext == "jpg"
    assert max(image.width, image.height) <= MAX_LONG_EDGE_PX + 1
    # 示意图 360×140pt，长宽比 2.57：渲染出来的长宽比要对得上（不是整页）
    assert image.width / image.height == pytest.approx(360 / 140, rel=0.05)


def test_whole_page_vector_page_yields_exactly_one_image(tmp_path):
    """整页图片页：无位图 + 所有簇 union > 60% + 文字 < 50 → 只产 1 张整页图。

    这张页由 40 条**各自 <1%** 的细线拼成：先判整页（union 84%）再剔小簇才有图，
    顺序写反就是 0 张；判据也必须用 union，单个簇永远到不了 60%。
    """
    path = vector_hatched_page_pdf(tmp_path / "hatched.pdf", text_chars=10)

    images = images_of(path)

    assert len(images) == 1
    image = images[0]
    assert (image.page_number, image.image_index) == (1, 0)
    assert image.source == SOURCE_VECTOR_REGION
    # 整页渲染：长宽比跟着页走（600×400 → 1.5），不是某个小簇
    assert image.width / image.height == pytest.approx(PAGE_WIDTH / PAGE_HEIGHT, rel=0.03)


def test_tiled_whole_page_with_short_text_is_one_image(tmp_path):
    """12 个各自 7% 的方块铺满整页 + 10 个字：同样只产 1 张整页图（走的是 union）。"""
    path = vector_page_pdf(tmp_path / "tiled-10.pdf", text_chars=10)

    images = images_of(path)

    assert len(images) == 1
    assert images[0].source == SOURCE_VECTOR_REGION
    assert images[0].width / images[0].height == pytest.approx(
        PAGE_WIDTH / PAGE_HEIGHT, rel=0.03
    )


def test_whole_page_vector_needs_short_text(tmp_path):
    """铺满页的单个矢量块：45 个字 → 整页图；60 个字 → 当背景板丢掉。

    60 个**字符** = 12 个词：如果实现把 `text_len` 换成词数，后一条会翻成「产出 1 张」。
    """
    short = images_of(color_block_pdf(tmp_path / "block-45.pdf", text_chars=45))
    long = images_of(color_block_pdf(tmp_path / "block-60.pdf", text_chars=60))

    assert len(short) == 1
    assert short[0].source == SOURCE_VECTOR_REGION
    assert long == []


def test_tiled_whole_page_with_long_text_keeps_clusters(tmp_path):
    """同样铺满整页，但被拆成 12 个簇、正文 60 字：A' 不触发，路线 C 出 12 张。"""
    path = vector_page_pdf(tmp_path / "tiled-60.pdf", text_chars=60)

    images = images_of(path)

    assert len(images) == 12
    assert all(image.source == SOURCE_VECTOR_REGION for image in images)


def test_big_figure_split_into_clusters_keeps_route_c(tmp_path):
    """铺满页的大图被拆成多簇 + 正文 >50 字：路线 C 的图仍然要出来。

    拦住「一看见整页 union >60% 就吞成一张整页图」的写法：这一页 12 块大图（各 7%）
    必须各自成图，20 个 <1% 的小标记按 b) 丢掉；有正文时不能把整页当一张图。
    """
    path = mosaic_pdf(tmp_path / "mosaic.pdf", text_chars=120)

    images = images_of(path)

    assert len(images) == 12
    assert all(image.source == SOURCE_VECTOR_REGION for image in images)
    # 每块 140×120pt，渲染到长边 512（zoom 3.6 封顶 3.0 → 420×360 太宽？取 512 封顶）
    assert all(image.width <= MAX_LONG_EDGE_PX + 1 for image in images)


def test_color_block_with_text_is_dropped(tmp_path):
    """负例：铺满 85% 页的矢量色块 + 正文 → 有正文的整页单簇是背景板，不产图。"""
    path = color_block_pdf(tmp_path / "block.pdf", text_chars=120)

    assert images_of(path) == []


def test_vector_images_are_capped_at_twelve(tmp_path):
    """一页 16 个各自 ≥1% 的簇，只留 12 个（探针实测过滤后单页最多 13 张）。"""
    path = vector_cluster_pdf(tmp_path / "many.pdf", clusters=16, text_chars=120)

    images = images_of(path)

    assert MAX_VECTOR_IMAGES == 12
    assert len(images) == 12
    assert [image.image_index for image in images] == list(range(12))


# --------------------------------------------------------------------------
# 4. 内嵌图（xref=0）：去重键只能走 digest，且必须 `.hex()` 再拼
# --------------------------------------------------------------------------


def test_inline_image_is_extracted(tmp_path):
    """WPS 课件那种内嵌图：`get_images()` 一条都不给，靠 `get_image_info` 才看得见。

    这一条同时钉 `digest.hex()`：直接 `f"i{digest}"` 会 TypeError，页面被降级成
    「没有图」，断言就红。
    """
    path = inline_image_pdf(tmp_path / "inline.pdf", pages=1)

    images = images_of(path)

    assert len(images) == 1
    image = images[0]
    assert image.source == SOURCE_BITMAP_REGION  # 300×200pt = 25% 页面积
    assert image.ext == "jpg"  # xref=0 抽不到原字节，只能渲染


def test_repeated_inline_background_is_dropped(tmp_path):
    """6 页同一个内嵌背景（digest 相同）→ 6/6 ≥ 30%，整批丢。"""
    path = inline_image_pdf(tmp_path / "inline-repeat.pdf", pages=6, same_image=True)

    assert images_of(path) == []


def test_distinct_inline_images_are_kept(tmp_path):
    """每页内嵌图内容不同 → digest 不同 → 一张都不丢（键没有串味）。"""
    path = inline_image_pdf(tmp_path / "inline-distinct.pdf", pages=3, same_image=False)

    images = images_of(path)

    assert [image.page_number for image in images] == [1, 2, 3]


# --------------------------------------------------------------------------
# 5. 失败降级：单张失败只丢那一处
# --------------------------------------------------------------------------


def test_render_failure_drops_only_that_image(tmp_path, monkeypatch):
    """三页各一张图，渲染第二页时抛异常 → 只丢第二页，其余照常。"""
    path = bitmap_pdf(
        tmp_path / "failure.pdf", pages=3, source=(2048, 1365), same_image=False
    )
    real_render = pdf_images._render
    calls = {"count": 0}

    def flaky_render(page, rect, source_long_edge):
        calls["count"] += 1
        if calls["count"] == 2:
            raise RuntimeError("注入的渲染异常")
        return real_render(page, rect, source_long_edge)

    monkeypatch.setattr(pdf_images, "_render", flaky_render)

    images = images_of(path)

    assert [image.page_number for image in images] == [1, 3]


def test_metadata_failure_skips_only_that_page(tmp_path, monkeypatch):
    """第二页的 `get_image_info` 抛异常 → 这一页没有图，别的页照常。"""
    path = bitmap_pdf(
        tmp_path / "metadata-failure.pdf", pages=3, source=(2048, 1365), same_image=False
    )
    doc = fitz.open(str(path))
    real_get = fitz.Page.get_image_info

    def flaky_get(page, *args, **kwargs):
        if page.number == 1:
            raise RuntimeError("注入的元数据异常")
        return real_get(page, *args, **kwargs)

    monkeypatch.setattr(fitz.Page, "get_image_info", flaky_get)
    try:
        images = extract_page_images(doc)
    finally:
        doc.close()

    assert [image.page_number for image in images] == [1, 3]


# --------------------------------------------------------------------------
# 6. 解析器接上抽图（含整份失败降级）
# --------------------------------------------------------------------------


def test_parse_attaches_images_and_version(tmp_path):
    path = vector_figure_pdf(tmp_path / "parsed.pdf")

    parsed = PDFParser().parse(str(path))

    assert len(parsed.chunks) >= 1
    assert len(parsed.images) == 1
    assert parsed.image_extraction_version == IMAGE_EXTRACTION_VERSION


def test_parse_pages_also_extracts_images(tmp_path):
    """试卷路径（parse_pages）同样抽图：两条入口都在同一个打开着的 doc 上做。"""
    path = vector_figure_pdf(tmp_path / "parsed-pages.pdf")

    parsed = PDFParser().parse_pages(str(path))

    assert len(parsed.images) == 1
    assert parsed.image_extraction_version == IMAGE_EXTRACTION_VERSION


def test_parse_degrades_when_extraction_explodes(tmp_path, monkeypatch):
    """整份抽图炸了：正文照旧解析、图列表为空、版本留 NULL（诚实地说没抽成）。"""

    def boom(doc):
        raise RuntimeError("注入的整份失败")

    monkeypatch.setattr(pdf_parser, "extract_page_images", boom)

    parsed = PDFParser().parse(str(vector_figure_pdf(tmp_path / "boom.pdf")))

    assert parsed.images == []
    assert parsed.image_extraction_version is None
    assert len(parsed.chunks) >= 1


def test_non_pdf_has_no_images():
    """DOCX 不抽图：`images` 空、版本 NULL（NULL 与「抽过、0 张」不是一回事）。"""
    from parsers.docx_parser import DocxParser

    from notebook_test_utils import BACKEND_ROOT

    fixture = BACKEND_ROOT / "tests" / "fixtures" / "os-ch3-scheduling.docx"

    parsed = DocxParser().parse(str(fixture))

    assert parsed.images == []
    assert parsed.image_extraction_version is None


