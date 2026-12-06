
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from math import ceil
from typing import Iterable, List, Sequence

import pymupdf as fitz
import structlog

logger = structlog.get_logger()

SOURCE_PAGE_BITMAP = "page-bitmap"
SOURCE_BITMAP_REGION = "bitmap-region"
SOURCE_VECTOR_REGION = "vector-region"

IMAGE_EXTRACTION_VERSION = 1

MIN_AREA_RATIO = 0.01
REPEAT_PAGE_RATIO = 0.30
REPEAT_MIN_PAGES = 2
PAGE_BITMAP_RATIO = 0.60
VECTOR_PAGE_RATIO = 0.60
VECTOR_PAGE_TEXT_LEN = 50
MAX_VECTOR_IMAGES = 12
VECTOR_ASPECT_MIN = 0.2
VECTOR_ASPECT_MAX = 5.0

MAX_LONG_EDGE_PX = 512
JPEG_QUALITY = 80
MAX_ZOOM = 3.0
RENDERED_EXT = "jpg"


@dataclass(frozen=True)
class PageImage:

    page_number: int
    image_index: int
    data: bytes
    ext: str
    width: int
    height: int
    source_width: int
    source_height: int
    source: str

    @property
    def filename(self) -> str:
        """`{页}-{序号}.{ext}`。路径布局只有这一处，落盘方拿它拼。"""
        return f"{self.page_number}-{self.image_index}.{self.ext}"


@dataclass
class _Bitmap:

    page_number: int
    rect: fitz.Rect
    key: str
    xref: int
    source_width: int
    source_height: int
    source: str


@dataclass
class _VectorCluster:

    page_number: int
    rect: fitz.Rect
    key: str


def extract_page_images(doc) -> List[PageImage]:
    total_pages = len(doc)
    if total_pages <= 0:
        return []

    bitmaps: List[_Bitmap] = []
    failed_pages: set[int] = set()
    for page_number in range(1, total_pages + 1):
        try:
            bitmaps.extend(_page_bitmaps(doc, doc[page_number - 1], page_number))
        except Exception as exc:  # noqa: BLE001 —— 单页元数据失败只丢这一页
            failed_pages.add(page_number)
            _log_page_failure(page_number, "bitmap-metadata", exc)

    survivors = _without_repeats(bitmaps, total_pages)
    by_page: dict[int, list[_Bitmap]] = defaultdict(list)
    for candidate in survivors:
        by_page[candidate.page_number].append(candidate)

    whole_page_vectors: list[int] = []
    vector_clusters: List[_VectorCluster] = []
    for page_number in range(1, total_pages + 1):
        if by_page.get(page_number) or page_number in failed_pages:
            continue
        try:
            is_whole_page, clusters = _page_vectors(doc[page_number - 1], page_number)
        except Exception as exc:  # noqa: BLE001 —— 这一页按「没有矢量图」处理
            failed_pages.add(page_number)
            _log_page_failure(page_number, SOURCE_VECTOR_REGION, exc)
            continue
        if is_whole_page:
            whole_page_vectors.append(page_number)
        vector_clusters.extend(clusters)

    vector_by_page: dict[int, list[_VectorCluster]] = defaultdict(list)
    for cluster in _without_repeats(vector_clusters, total_pages):
        vector_by_page[cluster.page_number].append(cluster)
    for clusters in vector_by_page.values():
        clusters.sort(key=lambda cluster: abs(cluster.rect), reverse=True)
        del clusters[MAX_VECTOR_IMAGES:]

    images: List[PageImage] = []
    for page_number in range(1, total_pages + 1):
        page = doc[page_number - 1]
        candidates = by_page.get(page_number)
        if candidates:
            for index, candidate in enumerate(candidates):
                try:
                    images.append(_store_bitmap(doc, page, candidate, index))
                except Exception as exc:  # noqa: BLE001 —— 只丢这一张
                    failed_pages.add(page_number)
                    _log_page_failure(page_number, candidate.source, exc)
            continue
        if page_number in whole_page_vectors:
            try:
                data, width, height = _render(page, page.rect, None)
                images.append(_vector_image(page_number, 0, data, width, height))
            except Exception as exc:  # noqa: BLE001
                failed_pages.add(page_number)
                _log_page_failure(page_number, SOURCE_VECTOR_REGION, exc)
            continue
        for index, cluster in enumerate(vector_by_page.get(page_number, [])):
            try:
                data, width, height = _render(page, cluster.rect, None)
                images.append(_vector_image(page_number, index, data, width, height))
            except Exception as exc:  # noqa: BLE001 —— 只丢这一张
                failed_pages.add(page_number)
                _log_page_failure(page_number, SOURCE_VECTOR_REGION, exc)

    if failed_pages and len(failed_pages) * 2 > total_pages:
        logger.warning(
            "page_images_degraded",
            pages=total_pages,
            failed_pages=len(failed_pages),
        )
    return images




def _page_bitmaps(doc, page, page_number: int) -> List[_Bitmap]:
    infos = page.get_image_info()
    if not infos:
        return []

    page_area = abs(page.rect)
    if page_area <= 0:
        return []

    xrefs = page.get_images(full=True)
    if len(xrefs) == len(infos) and all(entry[0] for entry in xrefs):
        keys = [f"x{entry[0]}" for entry in xrefs]
        xref_by_index = [int(entry[0]) for entry in xrefs]
    else:
        infos = page.get_image_info(xrefs=True)
        keys, xref_by_index = _digest_keys(page_number, infos)

    bitmaps: List[_Bitmap] = []
    for index, info in enumerate(infos):
        rect = fitz.Rect(info["bbox"]) & page.rect
        if rect.is_empty:
            continue
        coverage = abs(rect) / page_area
        if coverage < MIN_AREA_RATIO:
            continue
        bitmaps.append(
            _Bitmap(
                page_number=page_number,
                rect=rect,
                key=keys[index],
                xref=xref_by_index[index],
                source_width=int(info["width"]),
                source_height=int(info["height"]),
                source=(
                    SOURCE_PAGE_BITMAP
                    if coverage >= PAGE_BITMAP_RATIO
                    else SOURCE_BITMAP_REGION
                ),
            )
        )
    return bitmaps


def _digest_keys(page_number: int, infos: Sequence[dict]) -> tuple[list[str], list[int]]:
    keys: list[str] = []
    xref_by_index: list[int] = []
    for info in infos:
        digest = info.get("digest")
        if digest:
            keys.append(f"i{digest.hex()}")
        else:
            keys.append(f"p{page_number}n{info.get('number', len(keys))}")
        xref_by_index.append(int(info.get("xref") or 0))
    return keys, xref_by_index


def _without_repeats(
    candidates: Sequence, total_pages: int
) -> List:
    pages_per_key: dict[str, set[int]] = defaultdict(set)
    for candidate in candidates:
        pages_per_key[candidate.key].add(candidate.page_number)

    threshold = max(REPEAT_MIN_PAGES, ceil(total_pages * REPEAT_PAGE_RATIO))
    return [
        candidate
        for candidate in candidates
        if len(pages_per_key[candidate.key]) < threshold
    ]


def _store_bitmap(doc, page, candidate: _Bitmap, index: int) -> PageImage:
    source_long = max(candidate.source_width, candidate.source_height)
    if source_long <= MAX_LONG_EDGE_PX and candidate.xref > 0:
        raw = doc.extract_image(candidate.xref)
        return PageImage(
            page_number=candidate.page_number,
            image_index=index,
            data=raw["image"],
            ext=raw["ext"],
            width=int(raw["width"]),
            height=int(raw["height"]),
            source_width=candidate.source_width,
            source_height=candidate.source_height,
            source=candidate.source,
        )

    data, width, height = _render(page, candidate.rect, source_long)
    return PageImage(
        page_number=candidate.page_number,
        image_index=index,
        data=data,
        ext=RENDERED_EXT,
        width=width,
        height=height,
        source_width=candidate.source_width,
        source_height=candidate.source_height,
        source=candidate.source,
    )




def _page_vectors(page, page_number: int) -> tuple[bool, List[_VectorCluster]]:
    clusters = page.cluster_drawings()
    if not clusters:
        return False, []

    page_rect = page.rect
    page_area = abs(page_rect)
    if page_area <= 0:
        return False, []

    rects = [fitz.Rect(cluster) & page_rect for cluster in clusters]
    rects = [rect for rect in rects if not rect.is_empty]
    if not rects:
        return False, []

    text_len = _text_len(page)

    union = fitz.Rect(rects[0])
    for rect in rects[1:]:
        union |= rect
    if abs(union) / page_area > VECTOR_PAGE_RATIO and text_len < VECTOR_PAGE_TEXT_LEN:
        return True, []

    kept: List[_VectorCluster] = []
    for rect in rects:
        ratio = abs(rect) / page_area
        if ratio < MIN_AREA_RATIO:
            continue
        if ratio > VECTOR_PAGE_RATIO and text_len >= VECTOR_PAGE_TEXT_LEN:
            continue
        if rect.height <= 0:
            continue
        if not VECTOR_ASPECT_MIN <= rect.width / rect.height <= VECTOR_ASPECT_MAX:
            continue
        kept.append(_VectorCluster(page_number, rect, _rect_key(rect)))

    return False, kept


def _rect_key(rect: fitz.Rect) -> str:
    return f"v{round(rect.x0)},{round(rect.y0)},{round(rect.x1)},{round(rect.y1)}"


def _text_len(page) -> int:
    return len(page.get_text().strip())


def _vector_image(
    page_number: int, index: int, data: bytes, width: int, height: int
) -> PageImage:
    return PageImage(
        page_number=page_number,
        image_index=index,
        data=data,
        ext=RENDERED_EXT,
        width=width,
        height=height,
        source_width=width,
        source_height=height,
        source=SOURCE_VECTOR_REGION,
    )




def _render(
    page, rect: fitz.Rect, source_long_edge: int | None
) -> tuple[bytes, int, int]:
    long_pt = max(rect.width, rect.height)
    if long_pt <= 0:
        raise ValueError(f"渲染区域没有面积：{tuple(rect)}")

    zoom = min(MAX_LONG_EDGE_PX / long_pt, MAX_ZOOM)
    if source_long_edge:
        zoom = min(zoom, source_long_edge / long_pt)

    pixmap = page.get_pixmap(clip=rect, matrix=fitz.Matrix(zoom, zoom), alpha=False)
    return (
        pixmap.tobytes("jpeg", jpg_quality=JPEG_QUALITY),
        pixmap.width,
        pixmap.height,
    )


def _log_page_failure(page_number: int, route: str, exc: Exception) -> None:
    logger.warning(
        "page_image_failed",
        page=page_number,
        route=route,
        error=str(exc)[:200],
    )
