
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




def _save(doc, tmp_path, name: str = "structure.docx") -> str:
    path = tmp_path / name
    doc.save(str(path))
    return str(path)


def _set_outline_level(element, level: int) -> None:
    ppr = element.find(qn("w:pPr"))
    if ppr is None:
        ppr = element.makeelement(qn("w:pPr"), {})
        element.append(ppr)
    ppr.append(ppr.makeelement(qn("w:outlineLvl"), {qn("w:val"): str(level)}))


def _three_heading_doc() -> Document:
    doc = Document()
    doc.add_heading("第3章 词法分析", level=1)
    doc.add_paragraph("本章讲词法分析的两条实现路线。")
    doc.add_heading("3.1 词法分析程序", level=2)
    doc.add_paragraph("词法分析程序把字符流变成记号流。")
    doc.add_heading("3.2 正则表达式", level=2)
    doc.add_paragraph("正则表达式是描述记号的代数。")
    return doc




def test_docx_heading_path_follows_outline_levels(tmp_path):
    structure = extract_docx_sections(_save(_three_heading_doc(), tmp_path))

    assert structure.source == SOURCE_OUTLINE
    assert [section.heading_path for section in structure.sections] == [
        "第3章 词法分析",
        "第3章 词法分析 > 3.1 词法分析程序",
        "第3章 词法分析 > 3.2 正则表达式",
    ]
    assert structure.sections[1].text == "词法分析程序把字符流变成记号流。"


def test_docx_toc_heading_is_not_a_heading(tmp_path):
    doc = _three_heading_doc()
    doc.paragraphs[0].insert_paragraph_before("目录", style="TOC Heading")

    structure = extract_docx_sections(_save(doc, tmp_path, "toc.docx"))

    paths = [section.heading_path for section in structure.sections]
    assert not any("目录" in path for path in paths), f"目录标题被当成节标题：{paths}"
    assert "目录" in "".join(section.text for section in structure.sections)


def test_docx_style_name_is_only_a_fallback(tmp_path):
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
    doc = Document()
    style = doc.styles.add_style("标题 1", WD_STYLE_TYPE.PARAGRAPH)
    _set_outline_level(style.element, 2)

    doc.add_paragraph("一、总则", style="标题 1")
    doc.add_paragraph("总则正文。")
    doc.add_heading("1.1 适用范围", level=2)
    doc.add_paragraph("适用范围正文。")
    doc.add_heading("1.2 生效日期", level=2)
    doc.add_paragraph("生效日期正文。")

    structure = extract_docx_sections(_save(doc, tmp_path, "override.docx"))

    assert [section.heading_path for section in structure.sections] == [
        "一、总则",
        "1.1 适用范围",
        "1.2 生效日期",
    ]




def test_gate1_too_few_headings_falls_back_to_none(tmp_path):
    doc = Document()
    doc.add_heading("第1章 引言", level=1)
    doc.add_paragraph("引言正文。")
    doc.add_heading("1.1 背景", level=2)
    doc.add_paragraph("背景正文。")

    structure = extract_docx_sections(_save(doc, tmp_path, "few.docx"))

    assert structure.source == SOURCE_NONE
    assert structure.section_count == 1
    assert structure.sections[0].heading_path == ""
    assert "第1章 引言" in structure.sections[0].text
    assert "1.1 背景" in structure.sections[0].text


def test_gate2_overlong_heading_is_treated_as_body(tmp_path):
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
    with structlog.testing.capture_logs() as logs:
        decided = resolve_source(
            SOURCE_HEADING,
            ["节一", None, None, None],
            file="封面很长的讲义.md",
        )

    assert decided == SOURCE_NONE
    assert [entry["event"] for entry in logs] == ["structure_low_coverage"]
    assert logs[0]["covered"] == 1 and logs[0]["chunks"] == 4

    assert resolve_source(SOURCE_HEADING, ["节一", "节二", None]) == SOURCE_HEADING
    assert resolve_source(SOURCE_HEADING, ["节一", None]) == SOURCE_HEADING
    assert resolve_source(SOURCE_HEADING, []) == SOURCE_NONE




def test_markdown_code_fence_sharp_is_not_a_heading():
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
    fence_body = structure.sections[1].text
    assert "# 这不是标题，是 shell 注释" in fence_body
    assert "## 这也不是标题" in fence_body
    assert "flex -o lex.yy.c lex.l" in fence_body


def test_markdown_heading_levels_nest_by_sharp_count():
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




def test_plain_text_has_no_structure():
    structure = extract_plain_text("第一段。\n\n第二段。")

    assert structure.source == SOURCE_NONE
    assert structure.section_count == 1
    assert structure.sections[0].heading_path == ""
    assert structure.sections[0].text == "第一段。\n\n第二段。"


def test_empty_text_yields_no_sections():
    assert extract_plain_text("   \n\n  ").sections == ()




def test_real_docx_fixture_yields_at_least_eight_sections():
    if not FIXTURE.exists():
        pytest.skip(f"缺少测试素材 {FIXTURE}")

    structure = extract_docx_sections(str(FIXTURE))

    assert structure.source == SOURCE_OUTLINE
    assert structure.section_count >= 8
    assert all(section.heading_path for section in structure.sections)
