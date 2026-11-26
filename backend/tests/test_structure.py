"""结构提取：三道整份级闸门 + DOCX 大纲级别 + Markdown 代码围栏。

接缝 = `parsers.structure` 的四个公开函数（`extract_*` 与 `resolve_source`）。
断言的是「抽出来的节和 heading_path 对不对」，不是「内部用了哪个字段」——
所以样式名兜底、大纲级别优先这类实现选择，只在它改变可观察结果时才被钉住。

四条闸门各有一条用例，命名以 `test_gate{N}_` 开头。
"""

from pathlib import Path

import pytest
import structlog
from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml.ns import qn

from parsers.structure import (
    MAX_HEADING_CHARS,
    SOURCE_HEADING,
    SOURCE_NONE,
    SOURCE_OUTLINE,
    extract_docx_sections,
    extract_markdown_sections,
    extract_plain_text,
    resolve_source,
)

pytestmark = pytest.mark.unit

FIXTURE = Path(__file__).parent / "fixtures" / "os-ch3-scheduling.docx"


# --------------------------------------------------------------------------
# DOCX 夹具构造
# --------------------------------------------------------------------------


def _save(doc, tmp_path, name: str = "structure.docx") -> str:
    path = tmp_path / name
    doc.save(str(path))
    return str(path)


def _set_outline_level(element, level: int) -> None:
    """给一个样式或段落的 XML 元素挂上 `w:pPr/w:outlineLvl`（没有高层 API）。

    OOXML schema 里 `w:pPr` 在 `w:style` 的子元素顺序中位于 `w:qFormat` 之后，
    这里直接 append；python-docx 按名字 find，读回来不受顺序影响。
    """
    ppr = element.find(qn("w:pPr"))
    if ppr is None:
        ppr = element.makeelement(qn("w:pPr"), {})
        element.append(ppr)
    ppr.append(ppr.makeelement(qn("w:outlineLvl"), {qn("w:val"): str(level)}))


def _three_heading_doc() -> Document:
    """最常见的形状：3 个标题、每个标题下有一行正文。"""
    doc = Document()
    doc.add_heading("第3章 词法分析", level=1)
    doc.add_paragraph("本章讲词法分析的两条实现路线。")
    doc.add_heading("3.1 词法分析程序", level=2)
    doc.add_paragraph("词法分析程序把字符流变成记号流。")
    doc.add_heading("3.2 正则表达式", level=2)
    doc.add_paragraph("正则表达式是描述记号的代数。")
    return doc


# --------------------------------------------------------------------------
# DOCX：标题从哪来
# --------------------------------------------------------------------------


def test_docx_heading_path_follows_outline_levels(tmp_path):
    """heading_path 是标题栈拼出来的路径，遇到同级/更高级标题要弹出。"""
    structure = extract_docx_sections(_save(_three_heading_doc(), tmp_path))

    assert structure.source == SOURCE_OUTLINE
    assert [section.heading_path for section in structure.sections] == [
        "第3章 词法分析",
        "第3章 词法分析 > 3.1 词法分析程序",
        "第3章 词法分析 > 3.2 正则表达式",
    ]
    # 标题行不进正文
    assert structure.sections[1].text == "词法分析程序把字符流变成记号流。"


def test_docx_toc_heading_is_not_a_heading(tmp_path):
    """`TOC Heading` 的大纲级别是 9（不是 0–8），它只是目录页的标题。"""
    doc = _three_heading_doc()
    doc.paragraphs[0].insert_paragraph_before("目录", style="TOC Heading")

    structure = extract_docx_sections(_save(doc, tmp_path, "toc.docx"))

    paths = [section.heading_path for section in structure.sections]
    assert not any("目录" in path for path in paths), f"目录标题被当成节标题：{paths}"
    # 当成正文留着，不丢内容
    assert "目录" in "".join(section.text for section in structure.sections)


def test_docx_style_name_is_only_a_fallback(tmp_path):
    """没有大纲级别的自定义样式「标题 1」靠样式名兜底认出来。

    这一条是**兜底**，不是主路径：真实的中文 Word 文档里 `w:name` 可能是
    「标题 1」而 `style_id` 是「标题1」，两者都不匹配 `HeadingN`。
    """
    doc = Document()
    doc.styles.add_style("标题 1", WD_STYLE_TYPE.PARAGRAPH)
    for title, body in [
        ("一、总则", "总则正文。"),
        ("二、术语", "术语正文。"),
        ("三、附则", "附则正文。"),
    ]:
        doc.add_paragraph(title, style="标题 1")
        doc.add_paragraph(body)

    structure = extract_docx_sections(_save(doc, tmp_path, "styled.docx"))

    assert structure.source == SOURCE_OUTLINE
    assert [section.heading_path for section in structure.sections] == [
        "一、总则",
        "二、术语",
        "三、附则",
    ]


def test_docx_outline_level_wins_over_style_name(tmp_path):
    """样式名说「1 级」，大纲级别说「第 3 级」——以大纲级别为准。

    这就是「读 `w:outlineLvl`，不要用样式名」的可观察后果：样式名兜底会把这个节
    当成 1 级，后面的 2 级标题就会嵌套进它；大纲级别说它是 3 级，2 级标题就该
    把它弹出栈。层级判断错了，heading_path 的嵌套关系就全错，而样式名在任何
    本地化版本的 Word 里都不可靠。
    """
    doc = Document()
    style = doc.styles.add_style("标题 1", WD_STYLE_TYPE.PARAGRAPH)
    _set_outline_level(style.element, 2)  # 2 → 第 3 级标题

    doc.add_paragraph("一、总则", style="标题 1")
    doc.add_paragraph("总则正文。")
    doc.add_heading("1.1 适用范围", level=2)
    doc.add_paragraph("适用范围正文。")
    doc.add_heading("1.2 生效日期", level=2)
    doc.add_paragraph("生效日期正文。")

    structure = extract_docx_sections(_save(doc, tmp_path, "override.docx"))

    assert [section.heading_path for section in structure.sections] == [
        "一、总则",
        # 2 级标题弹出 3 级的「一、总则」；样式名兜底会得到
        # 「一、总则 > 1.1 适用范围」——两种结果的差别就在这里
        "1.1 适用范围",
        "1.2 生效日期",
    ]


# --------------------------------------------------------------------------
# 闸门
# --------------------------------------------------------------------------


def test_gate1_too_few_headings_falls_back_to_none(tmp_path):
    """闸门 1：标题少于 3 个，整份按 `none` 处理，且标题行回到正文里。"""
    doc = Document()
    doc.add_heading("第1章 引言", level=1)
    doc.add_paragraph("引言正文。")
    doc.add_heading("1.1 背景", level=2)
    doc.add_paragraph("背景正文。")

    structure = extract_docx_sections(_save(doc, tmp_path, "few.docx"))

    assert structure.source == SOURCE_NONE
    assert structure.section_count == 1
    assert structure.sections[0].heading_path == ""
    # 没有结构时标题行只是普通文字，丢掉它就是丢内容
    assert "第1章 引言" in structure.sections[0].text
    assert "1.1 背景" in structure.sections[0].text


def test_gate2_overlong_heading_is_treated_as_body(tmp_path):
    """闸门 2：单条「标题」超过 80 字，多半是正文被误标，那一条按正文处理。

    只否掉那一条，不否整份——一条超长标题证明不了文档没有结构。
    """
    long_text = "这一段被误标成了标题样式，" + "填充" * 60
    assert len(long_text) > MAX_HEADING_CHARS

    doc = _three_heading_doc()
    doc.add_heading(long_text, level=2)
    doc.add_paragraph("紧跟在这段后面的正文。")

    structure = extract_docx_sections(_save(doc, tmp_path, "overlong.docx"))

    assert structure.source == SOURCE_OUTLINE
    assert [section.heading_path.split(" > ")[-1] for section in structure.sections] == [
        "第3章 词法分析",
        "3.1 词法分析程序",
        "3.2 正则表达式",
    ], "超长的那条被当成了标题"
    assert long_text in "".join(section.text for section in structure.sections)


def test_gate3_repeated_heading_downgrades_whole_file(tmp_path):
    """闸门 3：同一个标题占 ≥ 60% 的节 → 判为页眉/课程名，整份降级 `none`。

    边界仍然保留（那些重复标题确实是真实的位置边界），heading_path 也不清空：
    降级的只是「这份文件有可信的章节结构」这个判断。
    """
    doc = Document()
    for index in range(5):
        doc.add_heading("操作系统 2024 秋季学期", level=1)
        doc.add_paragraph(f"第 {index + 1} 页正文。")
    doc.add_heading("参考书目", level=1)
    doc.add_paragraph("参考书目正文。")

    structure = extract_docx_sections(_save(doc, tmp_path, "header.docx"))

    assert structure.source == SOURCE_NONE
    assert structure.section_count == 6, "页眉位置的节边界应当保留"
    assert structure.sections[0].heading_path == "操作系统 2024 秋季学期"


def test_gate4_low_coverage_marks_none_but_keeps_heading_path():
    """闸门 4：有 heading_path 的块不足一半 → `structure_source` 写 none。

    heading_path 本身不清空：它是真的，只是不足以代表整份文件。
    """
    with structlog.testing.capture_logs() as logs:
        decided = resolve_source(
            SOURCE_HEADING,
            ["节一", None, None, None],
            file="封面很长的讲义.md",
        )

    assert decided == SOURCE_NONE
    assert [entry["event"] for entry in logs] == ["structure_low_coverage"]
    assert logs[0]["covered"] == 1 and logs[0]["chunks"] == 4

    # 过半（2/3）就保住声明来源
    assert resolve_source(SOURCE_HEADING, ["节一", "节二", None]) == SOURCE_HEADING
    # 恰好一半也算够（< 0.5 才降级）
    assert resolve_source(SOURCE_HEADING, ["节一", None]) == SOURCE_HEADING
    # 没有任何块时不判成「有结构」
    assert resolve_source(SOURCE_HEADING, []) == SOURCE_NONE


# --------------------------------------------------------------------------
# Markdown
# --------------------------------------------------------------------------


def test_markdown_code_fence_sharp_is_not_a_heading():
    """代码围栏里的 `#` 不是标题——这是 Markdown 最容易错的一处。

    围栏里的 `#` 是 shell 注释，把它当标题会切出一个叫「这不是标题」的节，
    然后真正的节层级全乱。
    """
    text = """# 第3章 词法分析

本章讲两条路线。

## 3.1 用工具生成

```bash
# 这不是标题，是 shell 注释
## 这也不是标题
flex -o lex.yy.c lex.l
```

生成版一行代码就够。

## 3.2 手工实现

手工版要自己写状态机。
"""

    structure = extract_markdown_sections(text)

    assert structure.source == SOURCE_HEADING
    assert [section.heading_path for section in structure.sections] == [
        "第3章 词法分析",
        "第3章 词法分析 > 3.1 用工具生成",
        "第3章 词法分析 > 3.2 手工实现",
    ]
    # 围栏里的内容算正文，一个字都不能少
    fence_body = structure.sections[1].text
    assert "# 这不是标题，是 shell 注释" in fence_body
    assert "## 这也不是标题" in fence_body
    assert "flex -o lex.yy.c lex.l" in fence_body


def test_markdown_heading_levels_nest_by_sharp_count():
    """`#` 的个数即层级：3 个 `#` 比 2 个深一层，遇到 1 个 `#` 全弹出。"""
    text = """# 第一部分
正文一。
### 1.1.1 深一层
正文二。
## 1.2 中一层
正文三。
# 第二部分
正文四。
"""

    structure = extract_markdown_sections(text)

    assert [section.heading_path for section in structure.sections] == [
        "第一部分",
        "第一部分 > 1.1.1 深一层",
        "第一部分 > 1.2 中一层",
        "第二部分",
    ]


def test_markdown_inside_fence_does_not_open_a_section_without_closing():
    """围栏没闭合时，后面全部内容都算围栏内——不要凭空造标题。"""
    text = """# 第1章
正文一。
# 第2章
正文二。
# 第3章
正文三。
```python
# 未闭合的围栏
# 里面还有一行
"""

    structure = extract_markdown_sections(text)

    assert [section.heading_path for section in structure.sections] == [
        "第1章",
        "第2章",
        "第3章",
    ]


# --------------------------------------------------------------------------
# 纯文本
# --------------------------------------------------------------------------


def test_plain_text_has_no_structure():
    """TXT：没有结构是终态分支，走同一条闸门 1。"""
    structure = extract_plain_text("第一段。\n\n第二段。")

    assert structure.source == SOURCE_NONE
    assert structure.section_count == 1
    assert structure.sections[0].heading_path == ""
    assert structure.sections[0].text == "第一段。\n\n第二段。"


def test_empty_text_yields_no_sections():
    """空文件不产出空节——空节会变成零长度切片。"""
    assert extract_plain_text("   \n\n  ").sections == ()


# --------------------------------------------------------------------------
# 真实夹具
# --------------------------------------------------------------------------


def test_real_docx_fixture_yields_at_least_eight_sections():
    """验收：`os-ch3-scheduling.docx`（Heading1×1 + Heading2×7）切出 ≥ 8 节。"""
    if not FIXTURE.exists():
        pytest.skip(f"缺少测试素材 {FIXTURE}")

    structure = extract_docx_sections(str(FIXTURE))

    assert structure.source == SOURCE_OUTLINE
    assert structure.section_count >= 8
    assert all(section.heading_path for section in structure.sections)
