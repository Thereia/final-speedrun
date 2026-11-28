"""PDF 结构提取：把结构树 / 书签翻译成「节」，边界精确到页。

三条来源，按顺序试：

| 顺序 | `structure_source` | 判据 |
|---|---|---|
| 1 | `tree` | catalog 有 `StructTreeRoot`（或 `Marked`），且页内 `std ∈ H1..H6/Title` 的标题 ≥ 3 |
| 2 | `toc` | `get_toc()` 里合法条目 ≥ 3 |
| 3 | `none` | 都不成立 → `sections = ()`，调用方走逐页切块 |

判据的边界是「这信号是不是 PDF 自带的明文元数据」：书签是明文，结构树角色是明文，
两者都不需要模型理解。所以这个模块**不 import `llm/`**，也永远不猜标题——字号推断、
OCR、版面模型都在调研阶段被否掉了（`docs/archive/plan-structure-chunking.md` §4）。同理不用
`Document.to_chunks()`：它按版面猜标题（57 页课件里 26 条标题是项目符号），而且慢 20–30
倍（附录 B）。

## 页是唯一物理边界

每页整页归一个节，节 = 它覆盖的页的并集，块仍然逐页切（`PDFParser._split_pages_by_section`）。
这样三件事同时免费成立：块不跨页、块不跨节、块数/文本/页码逐块等于改造前。

## 闸门复用 S1 的四道，只有一条 PDF 侧加减

1. 标题数 < 3 → 整份 `none`
2. 单条标题 > 80 字 → **那一条**当正文（不建节）；另加 PDF 侧下限：去空白后 ≥ 2 字
3. 同名标题 ≥ 60% → 判页眉，整份 `none`
4. 覆盖率（有 `heading_path` 的块 < 50%）→ 由 `structure.resolve_source` 在切块之后跑

闸门 2 的 2 字下限是 PDF 专有的：结构树里 `/Lbl`（项目符号 `◼`）、幻灯片页码行（`3.7`）
很容易被标成标题角色，DOCX/Markdown 没有这种输入。

## 两个 API 的坑（都是实测）

- **`StructureBlock.number` 不是页码**：`691a521c` 的 31 个 `/H1` 块 `number` 几乎全是
  `8`，真实页是 7–40。用它当页码会让节静默错位，而且测试不会红。页号只能来自
  `enumerate(doc)` 的页下标 + 1。
- **`TEXT_COLLECT_STRUCTURE` 没有官方成文说明，而且版本敏感**：同一份文件、同一个 flag，
  PyMuPDF 1.28 与 2.1 给出的标题集合不同。所以 `tests/test_pdf_structure_snapshot.py`
  把结果连同 PyMuPDF 版本号一起钉住。

flags 用 `TEXT_COLLECT_STRUCTURE | (TEXTFLAGS_DICT & ~TEXT_PRESERVE_IMAGES)`：保住
dict 解析的默认语义（空白、连字），又不去解码图片。实测 91 页文件 0.06 s；写成
`TEXTFLAGS_DICT | TEXT_COLLECT_STRUCTURE` 是 0.88 s（慢 14 倍，`TEXT_PRESERVE_IMAGES`
会把每张图解码进 dict，而结构模式下顶层块全是 `type==2`，图根本不会出现）。
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Sequence

import pymupdf as fitz
import structlog

from parsers.structure import (
    MAX_HEADING_CHARS,
    MIN_HEADINGS,
    REPEAT_HEADING_RATIO,
    SOURCE_NONE,
    SOURCE_TOC,
    SOURCE_TREE,
)

logger = structlog.get_logger()

# PDF 侧的闸门 2 下限：去空白后至少 2 个字。
# 2 而不是 1：`◼`、`•` 这类项目符号恰好 1 字，`3`（幻灯片页码行）也是 1 字；
# 而 `3.1` 是 2 字，是真编号，必须放过。所以不用「过滤纯数字」的正则——长度下限已经
# 覆盖了它，再加一条正则就多一条要维护的规则。
MIN_HEADING_CHARS = 2

# 结构树解析的 flags，选法见模块 docstring 的实测表
_TREE_FLAGS = fitz.TEXT_COLLECT_STRUCTURE | (
    fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES
)

# 只认 std（标准角色名），不认 raw（导出工具的私有名：同一个 Sect 的 raw 是 Textbox，
# 跨文件不可比）。`Sect` / `Part` / `Div` / `L` / `LI` / `LBody` / `Span` / `P` /
# `Textbox` / `Document` 不建节：它们的语义是「版面块 / 分部」，不带级数。
_ROLE_LEVEL = {"H1": 1, "H2": 2, "H3": 3, "H4": 4, "H5": 5, "H6": 6, "Title": 1}

# 幻灯片的导出前缀：`Slide 12: 词法分析` / `幻灯片 12：词法分析`。
# 不写成「一律砍到第一个冒号」：标题自己可能带冒号
# （`Chapter 2: Operating-System Structures`），按「关键字 + 数字 + 冒号」剥才不会
# 吃掉正文。
_TOC_PREFIX = re.compile(r"^\s*(?:Slide|幻灯片)\s*\d+\s*[:：]\s*")


@dataclass(frozen=True)
class PdfSection:
    """一节：序号 + 标题路径 + 它覆盖的页（1 起、升序、连续）。

    **故意没有 `.text`**：`BaseParser._split_sections` 按 `.index` / `.heading_path` /
    `.text` 鸭子类型调用，而它的签名只有一个 `page_number` 套住全体块。如果这里也有
    `.text`，某天有人把它传给 `_split_sections`，结果就是**每一块都写节的首块页码**
    （PDF 一节跨多页），而且是静默的——没有异常、没有日志，只有引用跳错页。
    形状不同，误用就是 `AttributeError`。
    """

    index: int
    heading_path: str  # "" = 这一节前面没有标题（封面 / 习题页 / 书前的广告页）
    pages: tuple[int, ...]


@dataclass(frozen=True)
class PdfStructure:
    """一份 PDF 的结构提取结果。

    `source != none` 时 `sections` 的页并集**等于** `range(1, pages+1)`，不重不漏；
    `source == none` 时 `sections == ()`。

    `gate` 是诊断码：`ok` / `no_signal`（没标记也没书签）/ `min_headings` /
    `repeated` / `long_heading`（只丢了单条标题，不降档）/ `failed`（提取整体抛错）。
    """

    source: str
    sections: tuple[PdfSection, ...]
    headings: int = 0
    gate: str = "ok"


# --------------------------------------------------------------------------
# 对外：提取
# --------------------------------------------------------------------------


def extract_pdf_sections(doc, page_texts: Sequence[str]) -> PdfStructure:
    """从已打开的 PDF 抽节。**任何异常都只降级，不抛**。

    参数 `page_texts` 是调用方已经取过的逐页文本（`[doc[i].get_text() ...]`）：
    一是省一遍取文本，二是空页要跳过结构解析（一份 tagged 的扫描书不该白跑整本 dict）。

    失败为什么不能抛：`parsers/ingestion.py` 把解析器抛出的任何异常都包成 422
    「文件可能已损坏」。结构提取失败只是「这份文件没有节」，上传必须照常成功。
    """
    pages = len(page_texts)
    try:
        return _extract(doc, page_texts)
    except Exception as exc:  # noqa: BLE001 —— 见 docstring：失败降级，不抛
        logger.warning(
            "pdf_structure_failed", pages=pages, error=str(exc)[:200]
        )
        return PdfStructure(source=SOURCE_NONE, sections=(), gate="failed")


def _extract(doc, page_texts: Sequence[str]) -> PdfStructure:
    """两条来源按顺序试；都判负 → `none`。"""
    pages = len(page_texts)
    tagged = _has_structure_tree(doc)
    has_outline = _has_outline(doc)
    if not tagged and not has_outline:
        # 快路径：88 页未标记的文件不该为了一次注定失败的提取付钱
        return PdfStructure(source=SOURCE_NONE, sections=(), gate="no_signal")

    gate = "no_signal"
    headings = 0
    if tagged:
        structure = _finalize(_tree_headings(doc, page_texts), pages, SOURCE_TREE)
        if structure.source != SOURCE_NONE:
            return structure
        gate, headings = structure.gate, structure.headings

    if has_outline:
        structure = _finalize(_toc_headings(doc), pages, SOURCE_TOC)
        if structure.source != SOURCE_NONE:
            return structure
        gate, headings = structure.gate, structure.headings

    return PdfStructure(source=SOURCE_NONE, sections=(), headings=headings, gate=gate)


def _finalize(
    headings: Sequence[tuple[int, str, int]], pages: int, source: str
) -> PdfStructure:
    """跑闸门 1 / 2 / 3，再组装成节。

    闸门 2 在这里而不是在 finder 里：两条来源共用同一份判据，才不会有「树档漏过滤、
    书签档过滤」这种只对一个来源成立的行为。
    """
    kept: list[tuple[int, str, int]] = []
    dropped = 0
    for level, text, page in headings:
        compact = "".join((text or "").split())
        if not MIN_HEADING_CHARS <= len(compact) <= MAX_HEADING_CHARS:
            dropped += 1
            logger.info(
                "pdf_heading_dropped",
                page=page,
                chars=len(compact),
                text=(text or "")[:60],
            )
            continue
        kept.append((max(int(level or 1), 1), (text or "").strip(), page))

    # 闸门 1：标题太少，没有可用层级
    if len(kept) < MIN_HEADINGS:
        return PdfStructure(
            source=SOURCE_NONE, sections=(), headings=len(kept), gate="min_headings"
        )

    # 闸门 3：同名标题占比过高 = 页眉 / 课程名，不是章节名
    titles = [text for _, text, _ in kept]
    if _repeated_heading(titles):
        logger.info(
            "pdf_structure_repeated_heading",
            headings=len(kept),
            most_repeated=max(Counter(titles).values()),
        )
        return PdfStructure(
            source=SOURCE_NONE, sections=(), headings=len(kept), gate="repeated"
        )

    return PdfStructure(
        source=source,
        sections=_build_sections(kept, pages),
        headings=len(kept),
        gate="long_heading" if dropped else "ok",
    )


# --------------------------------------------------------------------------
# 来源 1：结构树
# --------------------------------------------------------------------------


def _has_structure_tree(doc) -> bool:
    """是否有结构树。`MarkInfo` 与 catalog 的 `StructTreeRoot` 两处任一命中即可。

    两处都查是因为导出工具不一致：实测有的文件 `Marked` 为真但 catalog 里没有
    `StructTreeRoot`，也有反过来的。读失败一律当「没有」——这只是快路径判据，判错
    只会少跑一次注定失败的提取，不会让上传失败。
    """
    try:
        if (doc.markinfo or {}).get("Marked"):
            return True
    except Exception:  # noqa: BLE001 —— 见 docstring
        pass
    try:
        catalog = doc.pdf_catalog()
        if catalog and doc.xref_get_key(catalog, "StructTreeRoot")[0] == "xref":
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


def _tree_headings(doc, page_texts: Sequence[str]) -> list[tuple[int, str, int]]:
    """结构树里的标题：(级别, 文本, 页)，按文档顺序，**一页最多一条**。

    **页号只能来自 `enumerate` 的页下标 + 1，禁止使用 `StructureBlock.number`**：
    实测 `691a521c` 的 31 个 `/H1` 块 `number` 几乎全是 `8`（真实页是 7–40）。用它会
    让节静默错位，而「块数/文本/页码逐块等于改造前」那条承诺会被击穿且测试不会红。

    三条实测出来的注意事项：

    1. 标题文本必须**递归**取：结构块会嵌套（`H2 → Span → type0`），只取一层会拿到空串
       （57 页课件第 5 页正是这个形状）。
    2. `std` 可能是空串；`bbox` 可能是负数（`3c8c6414` 第 7 页标题 `bbox.y0 = -1.9`），
       所以不拿 y 排序当「页首标题」。
    3. 块顺序是 MuPDF 的阅读顺序推断，不是逻辑顺序——只用它找标题，不用它拼正文。

    一页取第一条（按树顺序）：页是唯一边界单位，一页两节就只认一条。真出现多条的页
    记 `pdf_multi_heading_page`（本语料 0 例）。
    """
    found: list[tuple[int, str, int]] = []
    for index, text in enumerate(page_texts):
        if not text.strip():
            continue  # 空页跳过：tagged 的扫描书不该白跑整本 dict
        try:
            blocks = doc[index].get_text("dict", flags=_TREE_FLAGS).get("blocks") or []
        except Exception as exc:  # noqa: BLE001 —— 坏一页只丢那一页的标题
            logger.warning(
                "pdf_structure_page_failed", page=index + 1, error=str(exc)[:200]
            )
            continue

        roles: list[tuple[int, str]] = []
        _collect_heading_roles(blocks, roles)
        if not roles:
            continue
        if len(roles) > 1:
            logger.info("pdf_multi_heading_page", page=index + 1, headings=len(roles))
        level, title = roles[0]
        found.append((level, title, index + 1))
    return found


def _collect_heading_roles(blocks: Sequence[dict], out: list[tuple[int, str]]) -> None:
    """深度优先收集标题角色块（`(级别, 文本)`，按树顺序）。

    在标题块里不再往下找：标题块的子块是 Span/文本，不会有第二个标题角色。
    """
    for block in blocks:
        level = _ROLE_LEVEL.get((block.get("std") or "").strip())
        if level is not None:
            text = _leaf_text(block).strip()
            if text:  # std 命中但文本为空：这是坏标记，不能变成没有名字的节
                out.append((level, text))
            continue
        children = block.get("blocks")
        if children:
            _collect_heading_roles(children, out)


def _leaf_text(block) -> str:
    """递归取一个结构块里的全部文本。

    `type == 2` 是容器块（只有 `blocks`），没有 `lines`；叶子块是 `type == 0`。
    只取一层就掉进「拿到空串」的坑。
    """
    if block.get("type") == 2:
        return "".join(
            _leaf_text(child) for child in (block.get("blocks") or [])
        )
    return "".join(
        span.get("text") or ""
        for line in (block.get("lines") or [])
        for span in (line.get("spans") or [])
    )


# --------------------------------------------------------------------------
# 来源 2：书签
# --------------------------------------------------------------------------


def _has_outline(doc) -> bool:
    """是否有书签。读失败当「没有」：这只是快路径判据。"""
    try:
        return bool(doc.get_toc(simple=True))
    except Exception:  # noqa: BLE001 —— 见 docstring
        return False


def _toc_headings(doc) -> list[tuple[int, str, int]]:
    """书签里的标题：(级别, 文本, 页)，按 `get_toc()` 顺序。

    做的三件事：剥导出前缀、丢掉越界/空/超长条目、把 `level` 规整到 1 起。

    **不重建层级**：编号正则覆盖不到 `Chapter 7: Deadlocks` 这类无编号标题，会把这些页
    塞进错误的层级；而错的层级没有任何闸门能发现（业界结论：Docling 的
    `HeadingHierarchyOptions` 默认关闭，理由是「错的层级比没有层级更糟」）。有层级的
    书签（441 页教材：1/2/3 级共 245 条）直接用作者声明的 `level`，不需要我们猜。

    **同页多条的处理不在这里**：`get_toc` 按文档顺序返回，全部条目原样交给
    `_build_sections`，由它决定「该页归最后一条，其余条只进层级栈」。
    """
    entries = doc.get_toc(simple=True)
    pages = len(doc)
    found: list[tuple[int, str, int]] = []
    dropped = 0
    for entry in entries:
        level, title, page = (list(entry) + [None, None, None])[:3]
        title = _TOC_PREFIX.sub("", title or "").strip()
        if (
            not isinstance(page, int)
            or not 1 <= page <= pages
            or not MIN_HEADING_CHARS <= len(title) <= MAX_HEADING_CHARS
        ):
            dropped += 1
            continue
        found.append((max(int(level or 1), 1), title, page))

    if dropped:
        logger.info("pdf_toc_entry_dropped", dropped=dropped, entries=len(entries))
    return found


# --------------------------------------------------------------------------
# 组装节
# --------------------------------------------------------------------------


def _repeated_heading(titles: Sequence[str]) -> bool:
    """同名标题占全部标题的比例是否 ≥ 60%（判页眉 / 课程名）。

    与 S1 的 `structure._repeats_too_much` 是同一判据的两次实现：那是私有名，为了 4 行
    代码去改一个已评审合入的文件、再走一轮评审，成本大于收益。两条实现的等价性由
    `tests/test_pdf_structure.py::test_repeated_heading_gate_matches_docx` 钉住。
    """
    if len(titles) < 2:
        return False
    most = max(Counter(titles).values())
    return most / len(titles) >= REPEAT_HEADING_RATIO


def _build_sections(
    headings: Sequence[tuple[int, str, int]], pages: int
) -> tuple[PdfSection, ...]:
    """把（级别, 标题, 页）序列变成节：页是唯一边界，同名相邻页合并。

    规则（顺序有讲究）：

    1. 标题按 `(页, 出现顺序)` 排序（`sorted` 稳定，同页保持树/书签的原始顺序）。
    2. 同一页多条时**该页归最后一条**（最深、最具体的那条），其余条目不建节但参与
       标题栈。为什么是最后一条：`get_toc` 按文档顺序返回，同页最后一条是
       `第1章 > 1.1 > 1.1.1` 里最细的那个，出题的 `chapter` 字段信息量最大；取第一条
       会把整页归给「第1章」。为什么不拼成一条路径：一条 `heading_path` 只能表达一条
       路径，拼接会造出文档里不存在的路径。
    3. 第一个标题之前的页 → 第 0 节、`heading_path=""`（封面 / 目录 / 习题页）。
    4. 每个标题从它所在页开始，到下一个标题的前一页结束；最后一个标题延伸到最后一页。
    5. 相邻两节 `heading_path` 完全相同 → 合并（同一个知识点被挤成两三页，不该吃掉
       两三份出题配额）。不相邻的同名节不合并：那多是「本章小结」这类横向重复，合并
       会造出不连续的节，`MIN(c.chunk_index)` 就失去意义。
    """
    stack: list[tuple[int, str]] = []
    page_path: dict[int, str] = {}

    for order in sorted(range(len(headings)), key=lambda i: (headings[i][2], i)):
        level, title, page = headings[order]
        if not 1 <= page <= pages:
            continue  # 边界防御：页号越界不该造出一节
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, title))
        page_path[page] = " > ".join(text for _, text in stack)

    if not page_path:
        return ()

    starts = sorted(page_path)
    sections: list[PdfSection] = []
    if starts[0] > 1:
        sections.append(
            PdfSection(index=0, heading_path="", pages=tuple(range(1, starts[0])))
        )

    for position, page in enumerate(starts):
        end = starts[position + 1] - 1 if position + 1 < len(starts) else pages
        path = page_path[page]
        span = tuple(range(page, end + 1))
        if sections and sections[-1].heading_path == path:
            previous = sections[-1]
            sections[-1] = PdfSection(
                index=previous.index, heading_path=path, pages=previous.pages + span
            )
            continue
        sections.append(
            PdfSection(index=len(sections), heading_path=path, pages=span)
        )

    return tuple(sections)
