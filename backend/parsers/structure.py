"""结构提取：把 DOCX 的大纲级别与 Markdown 的 `#` 翻译成「节」。

对外三样东西：

- `Section` / `Structure`：一节的形状与提取结果
- `extract_docx_sections` / `extract_markdown_sections` / `extract_plain_text`：逐格式提取
- `resolve_source`：覆盖率闸门（要等块都切好了才判得了）

## 为什么要闸门

结构提取最容易出现的失败不是「抽不到」，而是「抽出了一堆垃圾还标成功」：正文被误标
成标题、每页页眉都变成一节、全篇只有两三个标题却把 90% 的正文塞进第一节。这些情况
下 `structure_source=heading` 会让下游（出题、检索展示）以为「按节组织好了」，实际
比按长度切更糟。所以四道闸门是**否定式**的，宁可变 `none` 也不假装有结构：

1. 标题数 < 3：没有可用层级，整份退回按长度切
2. 单条标题 > 80 字：多半是正文被误标成标题，**那一条**按正文处理（不算标题）
3. 同一标题文本出现在 ≥ 60% 的节上：页眉 / 课程名，整份降级 `none`
4. 最终覆盖率（有 `heading_path` 的块占比）< 0.5：标 `none`，**但已抽到的
   `heading_path` 不清空**——它是真的，只是不足以代表整份文件

闸门 2 是唯一「只否掉一条、不否否整份」的：一条超长标题不能证明整份文档没有结构，
但能证明那一段是正文。其余三道都是整份级别的判断。

## structure_source 的五个值

| 值 | 含义 | 谁来写 |
|---|---|---|
| `heading` | 标题来自文档标记本身（Markdown 的 `#`） | `extract_markdown_sections` |
| `outline` | 标题来自 DOCX 的大纲级别（`w:outlineLvl`） | `extract_docx_sections` |
| `tree` | 标题来自 PDF 的结构树（`H1..H6` 角色） | `parsers.pdf_structure` |
| `toc` | 标题来自 PDF 的书签 | `parsers.pdf_structure` |
| `none` | 没有结构，按长度切 | 闸门判负 / TXT / PDF 无结构 |

「有结构」的来源分开记，是因为它们的可信度不同：Markdown 的 `#` 是作者手写的
标记，不会有误判；DOCX 的大纲级别依赖写文档的人真的按大纲标题排版，误判概率高得多；
PDF 的两种来源都是作者在导出工具里声明的（tagged 角色 / 书签），但 PDF 侧还要多过
一道「标题不能只有 1 个字」的下限（`◼` 这类项目符号）。将来要按来源做 A/B 时，
这一列就是分组键。
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Iterable, Optional, Sequence

import structlog

logger = structlog.get_logger()

# 结构来源
SOURCE_HEADING = "heading"
SOURCE_OUTLINE = "outline"
SOURCE_TREE = "tree"
SOURCE_TOC = "toc"
SOURCE_NONE = "none"

# 闸门参数。改任何一个都要同步 docs/archive/spec-s1-structured-chunking.md §3。
MIN_HEADINGS = 3
MAX_HEADING_CHARS = 80
REPEAT_HEADING_RATIO = 0.6
MIN_COVERAGE = 0.5

# DOCX 的 w:outlineLvl 取值 0–8 是 1–9 级标题；9 是 TOC Heading（目录标题），不是标题
DOCX_TOC_HEADING_LEVEL = 9

# style_id / style.name 兜底信号：w:outlineLvl 缺失时的次要依据。
# 顺序有讲究——style_id 是文件里的英文标识，比 style.name 稳（后者可能是「标题 1」）。
_HEADING_STYLE_ID = re.compile(r"^Heading([1-9])$")
_HEADING_STYLE_NAME = re.compile(r"^(?:Heading|标题) ?([1-9])$")


@dataclass(frozen=True)
class Section:
    """一节：序号 + 标题路径 + 正文（正文里**不含**标题行）。

    `heading_path` 为空串表示「这一节前面没有标题」（封面、目录、摘要）。
    """

    index: int
    heading_path: str
    text: str


@dataclass(frozen=True)
class Structure:
    """一份文件的结构提取结果。`sections` 永远至少一节（没有结构时是整份一节）。"""

    source: str
    sections: tuple[Section, ...]

    @property
    def section_count(self) -> int:
        return len(self.sections)


# --------------------------------------------------------------------------
# 正文组装：把「标题 / 正文」序列变成节
# --------------------------------------------------------------------------

# 一个条目：(大纲级别, 文本)。级别为 None 表示正文段落；级别从 1 起。
_Entry = tuple[Optional[int], str]


def _whole(entries: Sequence[_Entry]) -> tuple[Section, ...]:
    """把全部条目压成一节——没有可用结构时的形状。标题行也留在正文里。

    标题行在**有结构**时不进正文（它只进 `heading_path`）；但在没有结构时它只是
    一段普通文字，丢掉它就是丢内容。
    """
    text = "\n\n".join(t for _, t in entries if t and t.strip()).strip()
    return (Section(index=0, heading_path="", text=text),) if text else tuple()


def _sections(entries: Sequence[_Entry]) -> tuple[Section, ...]:
    """按标题切节，维护一个标题栈算 `heading_path`。

    标题行本身不进正文；连续两个标题之间的正文归后一个标题所在节。正文为空
    （两个标题挨着）时不产出空节——空节会变成零长度切片。
    """
    sections: list[Section] = []
    stack: list[tuple[int, str]] = []
    body: list[str] = []

    def flush() -> None:
        text = "\n\n".join(part for part in body if part.strip()).strip()
        body.clear()
        if text:
            path = " > ".join(title for _, title in stack)
            sections.append(
                Section(index=len(sections), heading_path=path, text=text)
            )

    for level, text in entries:
        if level is None:
            if text and text.strip():
                body.append(text)
            continue
        flush()
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, text))
    flush()

    return tuple(sections)


def _repeats_too_much(titles: Sequence[str]) -> bool:
    """同名标题占全部标题的比例是否 ≥ 60%（判页眉 / 课程名）。"""
    if len(titles) < 2:
        return False
    most = max(Counter(titles).values())
    return most / len(titles) >= REPEAT_HEADING_RATIO


def _assemble(entries: Sequence[_Entry], source: str) -> Structure:
    """跑闸门 1 / 3，然后组装成节。

    闸门 2（超长标题）在提取器里就处理掉了——那些段落根本没进 entries 的标题位。
    """
    headings = [text for level, text in entries if level is not None]

    if len(headings) < MIN_HEADINGS:
        return Structure(source=SOURCE_NONE, sections=_whole(entries))

    sections = _sections(entries)
    if not sections:
        # 整份只有标题、一行正文都没有：保留原文（标题就是全部内容）比产出 0 块好
        return Structure(source=SOURCE_NONE, sections=_whole(entries))

    if _repeats_too_much(headings):
        # 反复出现的标题是页眉/课程名，不是章节名。降级 none，但节边界仍是真的
        # （它就是那些页眉所在的位置），所以保留 sections 与 heading_path。
        logger.info(
            "structure_repeated_heading",
            headings=len(headings),
            most_repeated=max(Counter(headings).values()),
        )
        return Structure(source=SOURCE_NONE, sections=sections)

    return Structure(source=source, sections=sections)


# --------------------------------------------------------------------------
# 闸门 4：覆盖率
# --------------------------------------------------------------------------


def resolve_source(
    declared: str,
    heading_paths: Iterable[Optional[str]],
    *,
    file: str = "",
) -> str:
    """覆盖率闸门：有 `heading_path` 的块不足一半时把来源降为 `none`。

    只看块、不看节：一节被切成 10 块而另一节只有 1 块时，按节算覆盖率会把
    「大部分正文没有标题」这件事掩盖掉。`heading_path` 本身不清空——调用方把
    它照常写进库，降级的只是 `structure_source` 这一个判断。
    """
    if declared == SOURCE_NONE:
        return SOURCE_NONE
    paths = list(heading_paths)
    if not paths:
        return SOURCE_NONE
    covered = sum(1 for path in paths if path)
    ratio = covered / len(paths)
    if ratio < MIN_COVERAGE:
        logger.warning(
            "structure_low_coverage",
            file=file,
            covered=covered,
            chunks=len(paths),
            ratio=round(ratio, 3),
        )
        return SOURCE_NONE
    return declared


# --------------------------------------------------------------------------
# DOCX
# --------------------------------------------------------------------------


# WordprocessingML 的命名空间。python-docx 的 qn("w:pPr") 只是拼这串前缀，
# 这里直接写全名，免得为了拼字符串而在模块导入时就依赖 python-docx。
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_PPR = _W + "pPr"
_OUTLINE_LVL = _W + "outlineLvl"
_VAL = _W + "val"


def _ppr_outline_level(element) -> Optional[int]:
    """读一个元素的 `w:pPr/w:outlineLvl`（缺失返回 None）。

    `element` 既可以是段落（`CT_P`），也可以是样式（`CT_Style`）——两者的
    `pPr` 形状一样。
    """
    if element is None:
        return None
    try:
        ppr = element.find(_PPR)
    except (AttributeError, TypeError):
        return None
    node = None if ppr is None else ppr.find(_OUTLINE_LVL)
    if node is None:
        return None
    try:
        return int(node.get(_VAL))
    except (TypeError, ValueError):
        return None


def _style_outline_level(style) -> Optional[int]:
    """沿 base_style 链找样式定义里的大纲级别。

    这是判定标题**最可靠**的一条：`w:outlineLvl` 与界面语言、样式名、
    样式 id 全都无关。中文 Word 把 `w:name` 写成「标题 1」也不影响它。
    """
    seen: set[str] = set()
    while style is not None:
        marker = getattr(style, "style_id", None) or getattr(style, "name", "") or ""
        if marker in seen:
            break
        seen.add(marker)
        level = _ppr_outline_level(getattr(style, "element", None))
        if level is not None:
            return level
        style = getattr(style, "base_style", None)
    return None


def _paragraph_outline_level(paragraph) -> Optional[int]:
    """段落的大纲级别（0 起）；认不出来返回 None。

    三级信号，可靠性递减：
    1. 段落自己的 `w:pPr/w:outlineLvl`——手工设过大纲级别的段落
    2. 段落样式（含 base_style 链）定义里的 `w:outlineLvl`——语言无关，首选
    3. `style_id` 的 `HeadingN`，再退到 `style.name` 的 `Heading N` / `标题 N`
    """
    own = _ppr_outline_level(getattr(paragraph, "_p", None))
    if own is not None:
        return own

    style = getattr(paragraph, "style", None)
    level = _style_outline_level(style)
    if level is not None:
        return level

    style_id = (getattr(style, "style_id", None) or "") if style is not None else ""
    match = _HEADING_STYLE_ID.match(style_id)
    if match:
        return int(match.group(1)) - 1

    name = ((getattr(style, "name", None) or "") if style is not None else "").strip()
    match = _HEADING_STYLE_NAME.match(name)
    if match:
        return int(match.group(1)) - 1
    return None


def extract_docx_sections(file_path: str) -> Structure:
    """从 DOCX 抽节。**读大纲级别，不读样式名**——中文 Word 的样式名不可靠。

    只走 `doc.paragraphs`（顶层段落），表格与文本框里的段落不在内——这一点与
    改造前的行为一致，S1 不改。
    """
    from docx import Document

    doc = Document(file_path)
    entries: list[_Entry] = []
    for paragraph in doc.paragraphs:
        text = paragraph.text.strip()
        if not text:
            continue
        level = _paragraph_outline_level(paragraph)
        # 闸门 2：超长「标题」是正文被误标；TOC Heading（9）是目录标题，都不是标题
        if level is None or level >= DOCX_TOC_HEADING_LEVEL or len(text) > MAX_HEADING_CHARS:
            entries.append((None, text))
        else:
            entries.append((level + 1, text))

    return _assemble(entries, SOURCE_OUTLINE)


# --------------------------------------------------------------------------
# Markdown
# --------------------------------------------------------------------------

# 代码围栏的开合标记。围栏里出现的 # 是注释或内容，不是标题。
_FENCE_OPEN = re.compile(r"^ {0,3}(`{3,}|~{3,})")
# ATX 标题：1–6 个 #，后面必须有空白（CommonMark）。行尾的 # 是装饰，剥掉。
_ATX_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")


def extract_markdown_sections(text: str) -> Structure:
    """从 Markdown 抽节：`#` 的个数即层级，代码围栏里的 `#` 不算标题。

    标题行本身不进正文，只进 `heading_path`（与 LangChain 的
    `MarkdownHeaderTextSplitter(strip_headers=True)` 同一种取向）。
    """
    entries: list[_Entry] = []
    body: list[str] = []
    fence: Optional[str] = None

    def flush() -> None:
        joined = "\n".join(body).strip()
        body.clear()
        if joined:
            entries.append((None, joined))

    for line in text.splitlines():
        stripped = line.strip()

        if fence is not None:
            body.append(line)
            if stripped.startswith(fence):
                fence = None
            continue

        opening = _FENCE_OPEN.match(line)
        if opening:
            fence = opening.group(1)[:3]
            body.append(line)
            continue

        match = _ATX_HEADING.match(stripped)
        if match is None:
            body.append(line)
            continue

        title = match.group(2).strip()
        flush()
        if not title or len(title) > MAX_HEADING_CHARS:
            # 空标题 / 超长「标题」：按正文处理，别造出一个没用的节名
            body.append(title or stripped)
            continue
        entries.append((len(match.group(1)), title))

    flush()
    return _assemble(entries, SOURCE_HEADING)


# --------------------------------------------------------------------------
# 纯文本
# --------------------------------------------------------------------------


def extract_plain_text(text: str) -> Structure:
    """TXT：没有结构。走同一条 `_assemble`，闸门 1 自然判负。

    不特判 `source=none` 而是走闸门，是为了让「TXT 没有结构」与「DOCX 标题太少」
    走完全相同的分支——只有一条无结构路径，就不会有一条没被测试覆盖的路径。
    """
    return _assemble([(None, text)], SOURCE_NONE)
