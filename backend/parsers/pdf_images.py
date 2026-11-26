"""PDF 每页抽图：三条路线、两条过滤、缩略与失败降级。

纯函数：入一个**已经打开的** `pymupdf.Document`，出 `PageImage` 列表（字节留在内存里）。
不落盘、不写库、不碰 `ParsedDocument`。落盘在 `services/file_store.py`，写库在
`parsers/ingestion.py`，所以 S4 的「老文件重切」可以直接复用这三个函数。

## 三条路线（每页按顺序走，命中即停）

| 路线 | 触发条件 | source |
|---|---|---|
| A 整页位图 | 一张位图覆盖 ≥60% 页面积（扫描件/整页截图） | `page-bitmap` |
| B 位图区 | 位图覆盖 <60% 页面积（正文里插的图） | `bitmap-region` |
| A' 整页矢量图 | 没有活下来的位图，且所有矢量簇的 **union** >60% 页面积、正文 <50 字 | `vector-region` |
| C 矢量图区 | 同上但没有命中 A'，按簇矩形渲染 | `vector-region` |

位图路线优先：一张幻灯片里的示意图和它背后的位图是同一块内容，两条路线都跑会在同一页
产出两张图。矢量路线只在「这一页没有活下来的位图」时才走。

## 两条过滤（都在拿到像素之前判定，被丢的图不解码、不渲染、不落盘）

| 规则 | 阈值 | 位置 |
|---|---|---|
| 同一张图出现在 ≥30% 的页 | `同键页数 / 总页数 ≥ 0.30` 且 `同键页数 ≥ 2` | 跨页统计，整份文件一次 |
| 显示面积 <1% 页面积 | `显示面积 / 页面积 < 0.01`，按 `bbox ∩ page.rect` 算 | 每张图独立 |

## 缩略

长边 >512 才缩（渲染到 512、JPEG q80）；源像素 ≤512 且拿得到 xref 的按原字节直存
（扩展名跟着源走，PNG 线条图不重编码）；一律不放大。
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from math import ceil
from typing import Iterable, List, Sequence

import pymupdf as fitz
import structlog

logger = structlog.get_logger()

# 三条路线的名字，写进 page_images.source（varchar(16) 放得下）
SOURCE_PAGE_BITMAP = "page-bitmap"
SOURCE_BITMAP_REGION = "bitmap-region"
SOURCE_VECTOR_REGION = "vector-region"

# 抽图版本，写进 files.image_extraction_version。1 = S2 这套抽法。
# NULL（不写）才是「没抽过」——单页失败不影响这一列，整份炸了才留 NULL。
IMAGE_EXTRACTION_VERSION = 1

# 规则二：显示面积占比低于这个值的图是装饰（图标、页码线）
MIN_AREA_RATIO = 0.01
# 规则一：同一张图出现在这个比例的页上，就是背景
REPEAT_PAGE_RATIO = 0.30
# 但「≥2 页」这条反例保护不能省：1/1=100%、1/2=50% 都不该判成背景
REPEAT_MIN_PAGES = 2
# 位图覆盖到这个比例 → 路线 A（整页位图），否则路线 B（位图区）
PAGE_BITMAP_RATIO = 0.60
# 矢量：所有簇的 union 超过这个比例且正文够短 → 路线 A'（整页图）
VECTOR_PAGE_RATIO = 0.60
# 正文多长算「有正文」。口径写死：`len(page.get_text().strip())`，字符数
VECTOR_PAGE_TEXT_LEN = 50
# 一页最多产几张矢量图区（探针实测过滤后单页最多 13 张，第4章 p70）
MAX_VECTOR_IMAGES = 12
# 矢量簇的长宽比窗口：横贯色带（16.1、6.81）与细带（9.8–14.5）都在窗外
VECTOR_ASPECT_MIN = 0.2
VECTOR_ASPECT_MAX = 5.0

# 落盘长边上限与 JPEG 质量
MAX_LONG_EDGE_PX = 512
JPEG_QUALITY = 80
# 渲染缩放的上限：小图区（100pt 宽）不会被放大成 3 倍以上的一坨插值
MAX_ZOOM = 3.0
# 渲染产物的扩展名（page_images.ext）。直存时跟着源走。
RENDERED_EXT = "jpg"


@dataclass(frozen=True)
class PageImage:
    """一张落盘前的图：字节已在内存，其余字段就是 `page_images` 的列。

    `width/height` 是**落盘**尺寸（长边 >512 已被 clamp），`source_width/source_height`
    是源图像的像素尺寸；两者不同才能回答「哪些图该重抽高清」。
    """

    page_number: int  # 1 起，与 chunks.page_number 同一口径
    image_index: int  # 该页内 0 起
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
    """一张待判定的位图引用（候选，还没有像素）。"""

    page_number: int
    rect: fitz.Rect
    key: str  # 跨页稳定的去重键：`x{xref}` 或 `i{digest.hex()}`
    xref: int  # 0 = 内嵌图，拿不到原字节
    source_width: int
    source_height: int
    source: str


@dataclass
class _VectorCluster:
    """一个待判定的矢量簇（候选，还没有像素）。"""

    page_number: int
    rect: fitz.Rect
    key: str  # 位置键：同一处装饰在每页都出现在同一个矩形上


def extract_page_images(doc) -> List[PageImage]:
    """抽出一份 PDF 里的全部页图。

    顺序即结果顺序：按页号升序，页内按落盘序号。单页/单张失败只丢那一处，
    绝不向外抛——正文已经切好，一张图不该让整份上传失败。
    """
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

    # 矢量路线：先逐页收集（含 A' 判定），再做一次跨页的重复统计，最后才渲染。
    # 顺序不能反：装饰图（每页同一个位置的小方块）只有跨页看才认得出。
    whole_page_vectors: list[int] = []
    vector_clusters: List[_VectorCluster] = []
    for page_number in range(1, total_pages + 1):
        if by_page.get(page_number) or page_number in failed_pages:
            # 这页有活下来的位图（同一块内容）或元数据都没读出来，不再走矢量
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


# ----------------------------------------------------------------------
# 位图路线（A / B）
# ----------------------------------------------------------------------


def _page_bitmaps(doc, page, page_number: int) -> List[_Bitmap]:
    """这一页的位图候选（已过「面积 <1%」这条规则）。

    几何一律取 `get_image_info()`，**不用 `get_images()` 数图**：后者只列页面资源里的
    XObject，内嵌图（inline image，xref=0）一条都不给——四份 WPS 课件上它报
    30/18/7/14 次，实际引用是 118/106/74/107 次。

    去重键走两条取键路径（这是本单唯一为性能加的复杂度）：

    * 这一页没有内嵌图（`get_images()` 与 `get_image_info()` 条数相等且 xref 全 >0）：
      键 = `x{xref}`，xref 就是对象身份，免费。教材 441 页全走这条：`get_image_info()`
      0.40ms/页，而拿 digest 要 23.6ms/页。
    * 否则（WPS 课件，全是内嵌图）：换 `get_image_info(xrefs=True)` 拿 digest，
      键 = `i{digest.hex()}`。**digest 是 16 字节 bytes，不 `.hex()` 会 TypeError**，
      而这条路径是主路径不是边缘。
    """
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
    """内嵌图路径的键：`i` + digest 的**十六进制**，顺带取回 xref（内嵌图是 0）。"""
    keys: list[str] = []
    xref_by_index: list[int] = []
    for info in infos:
        digest = info.get("digest")
        if digest:
            keys.append(f"i{digest.hex()}")
        else:
            # 既没有 xref 也没有 digest：只能当这一处是独一份，不能用空 digest 拼
            # 同一个键（那会把不相干的两张图判成「重复背景」整批丢掉）
            keys.append(f"p{page_number}n{info.get('number', len(keys))}")
        xref_by_index.append(int(info.get("xref") or 0))
    return keys, xref_by_index


def _without_repeats(
    candidates: Sequence, total_pages: int
) -> List:
    """规则一：同一个键出现在 ≥30% 的页上 → 整批丢弃（背景板/每页同一处装饰）。

    位图与矢量簇共用这一条：位图的键是「这张图本身」（xref 或 digest），矢量的键是
    「这个矩形」（`cluster_drawings` 只圈描边与填充，同一处装饰在每页都落在同一个
    矩形上）。少了矢量这一半，Chapter 03 的 57 页里每页的页眉 logo（142×56）与
    左下角装饰（57×142）都会被当成图，47 页产出 110 张假图。
    """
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
    """把一张位图变成落盘字节：≤512 且有 xref 直存原字节，其余按矩阵渲染。"""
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


# ----------------------------------------------------------------------
# 矢量路线（A' / C）
# ----------------------------------------------------------------------


def _page_vectors(page, page_number: int) -> tuple[bool, List[_VectorCluster]]:
    """矢量路线的五步判定（§5.1 a–e）。返回 (是否整页图, 图区簇)。

    顺序不能写反：
    * a) 先看**整页**（所有簇的 union），再剔 <1% 小簇。反过来的话，一张铺满整页的
      矢量示意图会被拆成小簇后全丢掉，整页图永远判不出来。
    * b) 剔小簇之后 c)/d) 才在剩下的簇上判背景板与长宽比。
    """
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

    # 口径写死：字符数。别自己换成「词数」「非空白字符数」
    text_len = _text_len(page)

    # a) 整页是不是一张图：必须用所有簇的 union。cluster 容差只有 3pt，一张铺满整页的
    #    矢量示意图会被拆成很多小簇，单个簇永远到不了 60%
    union = fitz.Rect(rects[0])
    for rect in rects[1:]:
        union |= rect
    if abs(union) / page_area > VECTOR_PAGE_RATIO and text_len < VECTOR_PAGE_TEXT_LEN:
        return True, []

    kept: List[_VectorCluster] = []
    for rect in rects:
        ratio = abs(rect) / page_area
        # b) 小簇：装饰、单条箭头、页码线
        if ratio < MIN_AREA_RATIO:
            continue
        # c) 有正文却有一个铺满页的单簇 = 背景板。真的大图会被 3pt 容差拆成多簇，
        #    不会形成单个 >60% 的簇，所以这一步不会误杀大图
        if ratio > VECTOR_PAGE_RATIO and text_len >= VECTOR_PAGE_TEXT_LEN:
            continue
        # d) 长宽比窗口：横贯色带（16.1 / 6.81）与细带（9.8–14.5）都在窗外
        if rect.height <= 0:
            continue
        if not VECTOR_ASPECT_MIN <= rect.width / rect.height <= VECTOR_ASPECT_MAX:
            continue
        kept.append(_VectorCluster(page_number, rect, _rect_key(rect)))

    return False, kept


def _rect_key(rect: fitz.Rect) -> str:
    """矢量簇的跨页去重键：整数点坐标。同一处装饰在每页都在同一个矩形上。"""
    return f"v{round(rect.x0)},{round(rect.y0)},{round(rect.x1)},{round(rect.y1)}"


def _text_len(page) -> int:
    """这一页的「正文有多长」，口径写死成**字符数**。

    单拉一个函数是为了让口径只有一个出处：`len(page.get_text().strip())`。
    换成词数（`split()`）在中英文混排下量级完全不同，「50 字」的阈值会跟着漂。
    """
    return len(page.get_text().strip())


def _vector_image(
    page_number: int, index: int, data: bytes, width: int, height: int
) -> PageImage:
    """矢量图没有源像素：源尺寸就是渲染尺寸（没有放大这一步可言）。"""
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


# ----------------------------------------------------------------------
# 渲染与失败日志
# ----------------------------------------------------------------------


def _render(
    page, rect: fitz.Rect, source_long_edge: int | None
) -> tuple[bytes, int, int]:
    """按计算矩阵渲染一块区域，返回 (JPEG 字节, 像素宽, 像素高)。

    `zoom = min(512 / 区域长边, 3.0, 源像素长边 / 区域长边)`：
    ＊ 512 那一项是目标长边；
    * 3.0 那一项挡住「100pt 的小图区被放大 5 倍」；
    * 源像素那一项保证「源图本来就小于 512」时不会被插值放大（矢量传 None）。

    不抽原图再缩：不新增依赖就没有通用缩放器（Pillow 不在 requirements，
    `Pixmap.shrink()` 只能整数倍折半），所以大于 512 的一律按矩阵一次到位。
    """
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
