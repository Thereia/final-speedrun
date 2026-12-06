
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




def test_whole_page_bitmap_is_stored_as_original_bytes(tmp_path):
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
    path = bitmap_pdf(tmp_path / "scan.pdf", source=(2048, 1365), cover=1.0)

    images = images_of(path)

    assert len(images) == 1
    image = images[0]
    assert image.ext == "jpg"
    assert image.width in (MAX_LONG_EDGE_PX, MAX_LONG_EDGE_PX + 1)
    assert (image.source_width, image.source_height) == (2048, 1365)
    assert image.height == pytest.approx(341, abs=1)


def test_smaller_bitmap_region_is_not_upscaled(tmp_path):
    path = bitmap_pdf(tmp_path / "region.pdf", source=(300, 200), cover=0.2)

    images = images_of(path)

    assert len(images) == 1
    image = images[0]
    assert image.source == SOURCE_BITMAP_REGION
    assert image.ext == "png"
    assert (image.width, image.height) == (300, 200)


def test_icon_below_one_percent_is_dropped(tmp_path):
    assert images_of(icon_pdf(tmp_path / "icon.pdf")) == []




def test_repeated_background_is_dropped(tmp_path):
    path = bitmap_pdf(tmp_path / "background.pdf", pages=10, cover=1.0)

    assert images_of(path) == []


def test_distinct_bitmaps_on_each_page_are_kept(tmp_path):
    path = bitmap_pdf(tmp_path / "distinct.pdf", pages=3, same_image=False)

    images = images_of(path)

    assert [image.page_number for image in images] == [1, 2, 3]
    assert all(image.source == SOURCE_PAGE_BITMAP for image in images)


def test_two_page_file_is_not_treated_as_background(tmp_path):
    path = bitmap_pdf(tmp_path / "two.pdf", pages=2, same_image=False)

    assert len(images_of(path)) == 2




def test_vector_figure_is_extracted(tmp_path):
    path = vector_figure_pdf(tmp_path / "vector.pdf")

    images = images_of(path)

    assert len(images) == 1
    image = images[0]
    assert image.source == SOURCE_VECTOR_REGION
    assert image.ext == "jpg"
    assert max(image.width, image.height) <= MAX_LONG_EDGE_PX + 1
    assert image.width / image.height == pytest.approx(360 / 140, rel=0.05)


def test_whole_page_vector_page_yields_exactly_one_image(tmp_path):
    path = vector_hatched_page_pdf(tmp_path / "hatched.pdf", text_chars=10)

    images = images_of(path)

    assert len(images) == 1
    image = images[0]
    assert (image.page_number, image.image_index) == (1, 0)
    assert image.source == SOURCE_VECTOR_REGION
    assert image.width / image.height == pytest.approx(PAGE_WIDTH / PAGE_HEIGHT, rel=0.03)


def test_tiled_whole_page_with_short_text_is_one_image(tmp_path):
    path = vector_page_pdf(tmp_path / "tiled-10.pdf", text_chars=10)

    images = images_of(path)

    assert len(images) == 1
    assert images[0].source == SOURCE_VECTOR_REGION
    assert images[0].width / images[0].height == pytest.approx(
        PAGE_WIDTH / PAGE_HEIGHT, rel=0.03
    )


def test_whole_page_vector_needs_short_text(tmp_path):
    short = images_of(color_block_pdf(tmp_path / "block-45.pdf", text_chars=45))
    long = images_of(color_block_pdf(tmp_path / "block-60.pdf", text_chars=60))

    assert len(short) == 1
    assert short[0].source == SOURCE_VECTOR_REGION
    assert long == []


def test_tiled_whole_page_with_long_text_keeps_clusters(tmp_path):
    path = vector_page_pdf(tmp_path / "tiled-60.pdf", text_chars=60)

    images = images_of(path)

    assert len(images) == 12
    assert all(image.source == SOURCE_VECTOR_REGION for image in images)


def test_big_figure_split_into_clusters_keeps_route_c(tmp_path):
    path = mosaic_pdf(tmp_path / "mosaic.pdf", text_chars=120)

    images = images_of(path)

    assert len(images) == 12
    assert all(image.source == SOURCE_VECTOR_REGION for image in images)
    assert all(image.width <= MAX_LONG_EDGE_PX + 1 for image in images)


def test_color_block_with_text_is_dropped(tmp_path):
    path = color_block_pdf(tmp_path / "block.pdf", text_chars=120)

    assert images_of(path) == []


def test_vector_images_are_capped_at_twelve(tmp_path):
    path = vector_cluster_pdf(tmp_path / "many.pdf", clusters=16, text_chars=120)

    images = images_of(path)

    assert MAX_VECTOR_IMAGES == 12
    assert len(images) == 12
    assert [image.image_index for image in images] == list(range(12))




def test_inline_image_is_extracted(tmp_path):
    path = inline_image_pdf(tmp_path / "inline.pdf", pages=1)

    images = images_of(path)

    assert len(images) == 1
    image = images[0]
    assert image.source == SOURCE_BITMAP_REGION
    assert image.ext == "jpg"


def test_repeated_inline_background_is_dropped(tmp_path):
    path = inline_image_pdf(tmp_path / "inline-repeat.pdf", pages=6, same_image=True)

    assert images_of(path) == []


def test_distinct_inline_images_are_kept(tmp_path):
    path = inline_image_pdf(tmp_path / "inline-distinct.pdf", pages=3, same_image=False)

    images = images_of(path)

    assert [image.page_number for image in images] == [1, 2, 3]




def test_render_failure_drops_only_that_image(tmp_path, monkeypatch):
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




def test_parse_attaches_images_and_version(tmp_path):
    path = vector_figure_pdf(tmp_path / "parsed.pdf")

    parsed = PDFParser().parse(str(path))

    assert len(parsed.chunks) >= 1
    assert len(parsed.images) == 1
    assert parsed.image_extraction_version == IMAGE_EXTRACTION_VERSION


def test_parse_pages_also_extracts_images(tmp_path):
    path = vector_figure_pdf(tmp_path / "parsed-pages.pdf")

    parsed = PDFParser().parse_pages(str(path))

    assert len(parsed.images) == 1
    assert parsed.image_extraction_version == IMAGE_EXTRACTION_VERSION


def test_parse_degrades_when_extraction_explodes(tmp_path, monkeypatch):

    def boom(doc):
        raise RuntimeError("注入的整份失败")

    monkeypatch.setattr(pdf_parser, "extract_page_images", boom)

    parsed = PDFParser().parse(str(vector_figure_pdf(tmp_path / "boom.pdf")))

    assert parsed.images == []
    assert parsed.image_extraction_version is None
    assert len(parsed.chunks) >= 1


def test_non_pdf_has_no_images():
    from parsers.docx_parser import DocxParser

    from notebook_test_utils import BACKEND_ROOT

    fixture = BACKEND_ROOT / "tests" / "fixtures" / "os-ch3-scheduling.docx"

    parsed = DocxParser().parse(str(fixture))

    assert parsed.images == []
    assert parsed.image_extraction_version is None


