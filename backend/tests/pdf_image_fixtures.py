
from __future__ import annotations

import struct
import zlib
from pathlib import Path

import pymupdf as fitz

PAGE_WIDTH = 600.0
PAGE_HEIGHT = 400.0
PAGE_AREA = PAGE_WIDTH * PAGE_HEIGHT

ONE_PERCENT_AREA = PAGE_AREA * 0.01


def solid_png(width: int, height: int, color=(40, 80, 160)) -> bytes:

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
    line = "the quick brown fox jumps over the lazy dog "
    page.insert_text((20, 24), (line * (chars // len(line) + 1))[:chars], fontsize=7)


def build(path: Path, build_pages) -> Path:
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
    rect = fitz.Rect(10, 10, 10 + 60, 10 + 20)

    def build_pages(doc):
        page = doc.new_page(width=PAGE_WIDTH, height=PAGE_HEIGHT)
        page.insert_image(rect, stream=solid_png(24, 8))
        write_text(page, text_chars)

    return build(path, build_pages)


def _draw_figure(page, rect: fitz.Rect, rows: int = 4) -> None:
    page.draw_rect(rect, color=(0, 0, 0), width=1)
    for row in range(1, rows + 1):
        y = rect.y0 + rect.height * row / (rows + 1)
        page.draw_line((rect.x0 + 4, y), (rect.x1 - 4, y), color=(0, 0, 0), width=0.8)


def vector_figure_pdf(path: Path, *, text_chars: int = 120) -> Path:

    def build_pages(doc):
        page = doc.new_page(width=PAGE_WIDTH, height=PAGE_HEIGHT)
        _draw_figure(page, fitz.Rect(120, 120, 480, 260))
        write_text(page, text_chars)

    return build(path, build_pages)


def vector_page_pdf(path: Path, *, text_chars: int = 10) -> Path:

    def build_pages(doc):
        page = doc.new_page(width=PAGE_WIDTH, height=PAGE_HEIGHT)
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

    def build_pages(doc):
        page = doc.new_page(width=PAGE_WIDTH, height=PAGE_HEIGHT)
        page.draw_rect(
            fitz.Rect(10, 10, 590, 350), fill=(0.9, 0.9, 0.2), color=(0, 0, 0), width=1
        )
        write_text(page, text_chars)

    return build(path, build_pages)


def vector_hatched_page_pdf(path: Path, *, text_chars: int = 10) -> Path:

    def build_pages(doc):
        page = doc.new_page(width=PAGE_WIDTH, height=PAGE_HEIGHT)
        for index in range(40):
            y = 8 + index * 9
            page.draw_rect(
                fitz.Rect(12, y, 588, y + 4), fill=(0.8, 0.8, 0.8), width=0
            )
        write_text(page, text_chars)

    return build(path, build_pages)


def mosaic_pdf(path: Path, *, text_chars: int, noise: int = 20) -> Path:

    def build_pages(doc):
        page = doc.new_page(width=PAGE_WIDTH, height=PAGE_HEIGHT)
        for row in range(3):
            for column in range(4):
                x = 12 + column * 148
                y = 12 + row * 132
                page.draw_rect(
                    fitz.Rect(x, y, x + 140, y + 120), color=(0, 0, 0), width=1
                )
        for index in range(noise):
            x = 20 + (index % 10) * 58
            y = 390 + (index // 10) * 0
            page.draw_rect(fitz.Rect(x, 380, x + 14, 394), color=(0, 0, 0), width=1)
        write_text(page, text_chars)

    return build(path, build_pages)


def inline_image_pdf(path: Path, *, pages: int = 1, same_image: bool = True) -> Path:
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
