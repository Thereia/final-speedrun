
from __future__ import annotations

import sys
import time
from dataclasses import dataclass
from pathlib import Path

import pymupdf as fitz

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import parsers.pdf_images as pdf_images  # noqa: E402

CORPUS = Path(r"E:\code\final-speedrun\backend\uploads\files")


@dataclass(frozen=True)
class Sample:

    filename: str
    label: str


SAMPLES = (
    Sample("0da9788b-885c-4dd3-82a3-163cfcda3290.pdf", "编译原理 第3章 词法分析"),
    Sample("149fa780-b17d-490b-a8ce-f9fb0a11e642.pdf", "OS ch9（88 页）"),
    Sample("1a78f0ce-f3aa-49c1-a769-7886b3411978.pdf", "OS ch8（88 页）"),
    Sample("82c04c92-f8c0-46cc-8cf3-089a6c30b95f.pdf", "编译原理 第4章 语法分析"),
    Sample("814c831f-5321-4077-948e-52edd857eab5.pdf", "课程介绍（Keynote 导出）"),
    Sample("d5e39008-efe1-45bb-a339-16328d3bd05b.pdf", "教材（d5e39008，扫描）"),
)


@dataclass
class Row:
    label: str
    pages: int
    file_mb: float
    refs: int
    inline_pages: int
    icon_dropped: int
    repeat_dropped: int
    vector_pages: int
    kept: int
    kept_mb: float
    direct_store: int
    max_per_page: int
    seconds: float


def _stats(doc) -> tuple[int, int, int, int]:
    refs = 0
    inline_pages = 0
    candidates = []
    for page_number in range(1, len(doc) + 1):
        page = doc[page_number - 1]
        infos = page.get_image_info()
        refs += len(infos)
        xrefs = page.get_images(full=True)
        if infos and not (len(xrefs) == len(infos) and all(entry[0] for entry in xrefs)):
            inline_pages += 1
        candidates.extend(pdf_images._page_bitmaps(doc, page, page_number))
    survivors = pdf_images._without_repeats(candidates, len(doc))
    return (
        refs,
        inline_pages,
        refs - len(candidates),
        len(candidates) - len(survivors),
    )


def measure(sample: Sample) -> Row:
    path = CORPUS / sample.filename
    doc = fitz.open(str(path))
    try:
        refs, inline_pages, icon_dropped, repeat_dropped = _stats(doc)
        started = time.perf_counter()
        images = pdf_images.extract_page_images(doc)
        seconds = time.perf_counter() - started
        pages = len(doc)
    finally:
        doc.close()

    per_page: dict[int, int] = {}
    for image in images:
        per_page[image.page_number] = per_page.get(image.page_number, 0) + 1
    vector_pages = sum(
        1 for image in images if image.source == pdf_images.SOURCE_VECTOR_REGION
    )
    if vector_pages:
        vector_pages = len(
            {
                image.page_number
                for image in images
                if image.source == pdf_images.SOURCE_VECTOR_REGION
            }
        )
    return Row(
        label=sample.label,
        pages=pages,
        file_mb=path.stat().st_size / 1024 / 1024,
        refs=refs,
        inline_pages=inline_pages,
        icon_dropped=icon_dropped,
        repeat_dropped=repeat_dropped,
        vector_pages=vector_pages,
        kept=len(images),
        kept_mb=sum(len(image.data) for image in images) / 1024 / 1024,
        direct_store=sum(1 for image in images if image.ext != pdf_images.RENDERED_EXT),
        max_per_page=max(per_page.values(), default=0),
        seconds=seconds,
    )


def main() -> None:
    missing = [sample.filename for sample in SAMPLES if not (CORPUS / sample.filename).exists()]
    if missing:
        print(f"没找到语料（{CORPUS}）：{', '.join(missing)}")
        return

    rows = [measure(sample) for sample in SAMPLES]

    print(
        f"{'文件':<26}{'页':>5}{'MB':>8}{'引用':>6}{'内嵌页':>7}"
        f"{'图标丢':>7}{'重复丢':>7}{'矢量页':>7}{'保留':>6}{'保留MB':>8}"
        f"{'直存':>6}{'单页最多':>8}{'耗时':>8}"
    )
    for row in rows:
        print(
            f"{row.label:<26}{row.pages:>5}{row.file_mb:>8.2f}{row.refs:>6}"
            f"{row.inline_pages:>7}{row.icon_dropped:>7}{row.repeat_dropped:>7}"
            f"{row.vector_pages:>7}{row.kept:>6}{row.kept_mb:>8.2f}{row.direct_store:>6}"
            f"{row.max_per_page:>8}{row.seconds:>7.2f}s"
        )
    total = Row(
        label="合计",
        pages=sum(row.pages for row in rows),
        file_mb=sum(row.file_mb for row in rows),
        refs=sum(row.refs for row in rows),
        inline_pages=sum(row.inline_pages for row in rows),
        icon_dropped=sum(row.icon_dropped for row in rows),
        repeat_dropped=sum(row.repeat_dropped for row in rows),
        vector_pages=sum(row.vector_pages for row in rows),
        kept=sum(row.kept for row in rows),
        kept_mb=sum(row.kept_mb for row in rows),
        direct_store=sum(row.direct_store for row in rows),
        max_per_page=max(row.max_per_page for row in rows),
        seconds=sum(row.seconds for row in rows),
    )
    print(
        f"{total.label:<26}{total.pages:>5}{total.file_mb:>8.2f}{total.refs:>6}"
        f"{total.inline_pages:>7}{total.icon_dropped:>7}{total.repeat_dropped:>7}"
        f"{total.vector_pages:>7}{total.kept:>6}{total.kept_mb:>8.2f}{total.direct_store:>6}"
        f"{total.max_per_page:>8}{total.seconds:>7.2f}s"
    )
    print(
        f"\n抽成 {total.kept_mb:.2f}MB / {total.kept} 张，占源文件 "
        f"{total.kept_mb / total.file_mb * 100:.1f}%"
    )
    verify(rows)


def verify(rows: list[Row]) -> None:

    def row(label_prefix: str) -> Row:
        for item in rows:
            if item.label.startswith(label_prefix):
                return item
        raise AssertionError(f"语料表里没有 {label_prefix}")

    chapter3 = row("编译原理 第3章")
    chapter4 = row("编译原理 第4章")
    ch9 = row("OS ch9")
    ch8 = row("OS ch8")
    intro = row("课程介绍")
    book = row("教材")

    assert chapter3.vector_pages == 11, chapter3
    assert chapter3.kept == 24, chapter3

    assert ch9.repeat_dropped == 88, ch9
    assert ch8.repeat_dropped == 88, ch8
    assert ch9.kept == 21 and ch8.kept == 18, (ch9, ch8)

    assert book.kept == 433, book
    assert book.file_mb / book.kept_mb >= 7.5, book

    assert chapter4.kept == 103, chapter4
    assert chapter4.max_per_page == 13, chapter4

    assert intro.kept == 53, intro

    print("\n§12.2 四条断言全部通过（矢量图、重复背景、缩略体积、过滤不误杀）")


if __name__ == "__main__":
    main()
