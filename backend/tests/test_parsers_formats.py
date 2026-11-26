"""四种格式的解析器端到端：文件进得来，结构来源标对了，块不超限。

接缝 = `XxxParser().parse()` 返回的 `ParsedDocument`（`structure_source` /
`chunks[i].heading_path` / `chunks[i].section_idx` 就是"这份文件进了知识库之后
长什么样"）。

切点落在哪里不在这里测——那是 `test_chunking_params.py` 的事。
"""

from pathlib import Path

import pytest

from parsers.base import BaseParser
from parsers.docx_parser import DocxParser
from parsers.markdown_parser import MarkdownParser
from parsers.pdf_parser import PDFParser
from parsers.structure import SOURCE_HEADING, SOURCE_NONE
from parsers.txt_parser import TxtParser

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parent / "fixtures"
CHUNK_SIZE = BaseParser.CHUNK_SIZE
SENTENCE = "进程调度决定下一个获得处理器的进程这一句话用来测试切点位置。"


def _long_text(paragraphs: int = 6, sentences: int = 4) -> str:
    return "\n\n".join(
        "".join(SENTENCE for _ in range(sentences)) for _ in range(paragraphs)
    )


# --------------------------------------------------------------------------
# TXT
# --------------------------------------------------------------------------


def test_txt_file_is_accepted_and_split_by_length(tmp_path):
    """TXT：没有结构也要能进来，按 400 字切，不报错。"""
    path = tmp_path / "notes.txt"
    path.write_text(_long_text(), encoding="utf-8")

    parsed = TxtParser().parse(str(path))

    assert parsed.structure_source == SOURCE_NONE
    assert parsed.doc_type == "txt"
    assert len(parsed.chunks) > 1
    assert all(len(chunk.content) <= CHUNK_SIZE for chunk in parsed.chunks)
    # 整份一节：section_idx 恒为 0，但没有标题路径
    assert all(chunk.section_idx == 0 for chunk in parsed.chunks)
    assert all(chunk.heading_path is None for chunk in parsed.chunks)


def test_txt_reads_gbk_without_mojibake(tmp_path):
    """中文 Windows 上的 .txt 常常是 GBK，按 UTF-8 硬读会静默变成一堆替换字符。"""
    path = tmp_path / "gbk.txt"
    path.write_bytes("进程调度讲义。".encode("gbk"))

    parsed = TxtParser().parse(str(path))

    assert parsed.chunks[0].content == "进程调度讲义。"


# --------------------------------------------------------------------------
# Markdown
# --------------------------------------------------------------------------


def test_markdown_file_splits_by_heading_and_ignores_fence_sharp(tmp_path):
    """Markdown：按 `#` 切节，围栏里的 `#` 不算标题，检索块带 heading_path。"""
    path = tmp_path / "lex.md"
    path.write_text(
        "# 第3章 词法分析\n\n"
        "本章讲两条路线。\n\n"
        "## 3.1 工具生成\n\n"
        "```bash\n# 这不是标题\nflex -o lex.yy.c lex.l\n```\n\n"
        "生成版只要一行。\n\n"
        "## 3.2 手工实现\n\n" + "手工版要自己写状态机。" * 40 + "\n",
        encoding="utf-8",
    )

    parsed = MarkdownParser().parse(str(path))

    assert parsed.structure_source == SOURCE_HEADING
    assert {chunk.heading_path for chunk in parsed.chunks} == {
        "第3章 词法分析",
        "第3章 词法分析 > 3.1 工具生成",
        "第3章 词法分析 > 3.2 手工实现",
    }
    # 3.2 那一节超过 400 字，必须被切成多块且都还挂在同一节上
    manual = [
        chunk
        for chunk in parsed.chunks
        if chunk.heading_path == "第3章 词法分析 > 3.2 手工实现"
    ]
    assert len(manual) > 1
    assert all(chunk.section_idx == manual[0].section_idx for chunk in manual)
    assert all(len(chunk.content) <= CHUNK_SIZE for chunk in manual)
    # 围栏里的内容进正文，一个字不少
    assert "这不是标题" in "".join(chunk.content for chunk in parsed.chunks)


def test_markdown_doc_type_follows_suffix(tmp_path):
    """.md 与 .markdown 是两个后缀，doc_type 跟着后缀走，不合并成一个。"""
    path = tmp_path / "notes.markdown"
    path.write_text("# 一\n正文。\n# 二\n正文。\n# 三\n正文。\n", encoding="utf-8")

    assert MarkdownParser().parse(str(path)).doc_type == "markdown"


# --------------------------------------------------------------------------
# DOCX 与 PDF（真实夹具）
# --------------------------------------------------------------------------


def test_docx_fixture_chunks_respect_the_limit():
    """真实夹具：所有块 ≤ 400 字，8 节各归各的 section_idx。"""
    fixture = FIXTURES / "os-ch3-scheduling.docx"
    if not fixture.exists():
        pytest.skip(f"缺少测试素材 {fixture}")

    parsed = DocxParser().parse(str(fixture))

    assert max(len(chunk.content) for chunk in parsed.chunks) <= CHUNK_SIZE
    assert len({chunk.section_idx for chunk in parsed.chunks}) >= 8


def test_docx_low_coverage_marks_none_but_keeps_heading_path(tmp_path):
    """闸门 4 是在块切完之后判的：超长封面 + 三个短节 → 整份 none，块仍带 heading_path。"""
    from docx import Document

    path = tmp_path / "coverage.docx"
    doc = Document()
    doc.add_paragraph("封面说明文字。" * 220)  # 约 1540 字，先切成 4 块以上
    for title in ("3.1 甲", "3.2 乙", "3.3 丙"):
        doc.add_heading(title, level=2)
        doc.add_paragraph("一句话正文。")
    doc.save(str(path))

    parsed = DocxParser().parse(str(path))

    assert parsed.structure_source == SOURCE_NONE
    headed = [chunk for chunk in parsed.chunks if chunk.heading_path]
    assert headed, "heading_path 不该被清空"
    assert len(headed) < len(parsed.chunks)


def test_pdf_keeps_paging_and_has_no_structure():
    """1 页未标记 PDF：S3 之后仍然走 `none`，按页切、不报错。

    这是 S1 立的钉子，S3 不许把它弄红：`os-ch4-deadlock.pdf` 没有结构树也没有书签，
    所以结构提取必须在快路径上就判负，而不是"碰巧抽不到标题"。
    """
    fixture = FIXTURES / "os-ch4-deadlock.pdf"
    if not fixture.exists():
        pytest.skip(f"缺少测试素材 {fixture}")

    parsed = PDFParser().parse(str(fixture))

    assert parsed.structure_source == SOURCE_NONE
    assert parsed.doc_type == "pdf"
    assert parsed.chunks, "这份 PDF 是文本型，不该切出 0 块"
    assert all(chunk.page_number is not None for chunk in parsed.chunks)
    assert all(chunk.heading_path is None for chunk in parsed.chunks)
    assert all(chunk.section_idx is None for chunk in parsed.chunks)
    assert all(len(chunk.content) <= CHUNK_SIZE for chunk in parsed.chunks)


def _sections_of(path: Path):
    """夹具的节（独立于 `parse()` 再算一遍）：用来核对块的 `page_number` 落在节里。"""
    import pymupdf as fitz

    from parsers.pdf_structure import extract_pdf_sections

    doc = fitz.open(str(path))
    try:
        return extract_pdf_sections(doc, [doc[i].get_text() for i in range(len(doc))]).sections
    finally:
        doc.close()


def _page_by_page_chunks(path: Path):
    """今天的切块结果：逐页 `get_text()` → `_split_text(page_number=页号)`。

    这就是 S3 之前 `PDFParser.parse` 的循环体，一个字都没改；S3 的核心承诺是"只给块
    贴标签"，所以新路径的每一块都必须与它逐块相等。
    """
    import pymupdf as fitz

    doc = fitz.open(str(path))
    try:
        return [
            chunk
            for index in range(len(doc))
            for chunk in PDFParser()._split_text(doc[index].get_text(), page_number=index + 1)
        ]
    finally:
        doc.close()


def test_pdf_with_structure_labels_every_chunk():
    """带结构树的真实夹具：每块都有节，且块所在的页属于该节的页集合。"""
    fixture = FIXTURES / "pdf-tagged-deck.pdf"
    if not fixture.exists():
        pytest.skip(f"缺少测试素材 {fixture}")

    parsed = PDFParser().parse(str(fixture))

    assert parsed.structure_source == "tree"
    assert parsed.metadata["sections"] == 17
    assert len(parsed.chunks) == 26
    assert all(chunk.section_idx is not None for chunk in parsed.chunks)
    # 块不跨节：每块的页必须在它那一节的页集合里
    pages_by_section = {
        section.index: set(section.pages) for section in _sections_of(fixture)
    }
    assert all(
        chunk.page_number in pages_by_section[chunk.section_idx]
        for chunk in parsed.chunks
    )


def test_pdf_with_structure_keeps_chunk_contents():
    """核心承诺：块数、每块 `content`、`page_number` 逐块等于改造前。"""
    fixture = FIXTURES / "pdf-tagged-deck.pdf"
    if not fixture.exists():
        pytest.skip(f"缺少测试素材 {fixture}")

    parsed = PDFParser().parse(str(fixture))
    today = _page_by_page_chunks(fixture)

    assert len(parsed.chunks) == len(today)
    assert [chunk.content for chunk in parsed.chunks] == [chunk.content for chunk in today]
    assert [chunk.page_number for chunk in parsed.chunks] == [
        chunk.page_number for chunk in today
    ]


def test_pdf_tagged_without_heading_roles_is_none(monkeypatch):
    """打了标记但没有标题角色、也没有书签 → 仍走 `none`，块与今天逐块相等。"""
    fixture = FIXTURES / "pdf-tagged-deck.pdf"
    if not fixture.exists():
        pytest.skip(f"缺少测试素材 {fixture}")

    monkeypatch.setattr("parsers.pdf_structure._tree_headings", lambda doc, texts: [])

    parsed = PDFParser().parse(str(fixture))
    today = _page_by_page_chunks(fixture)

    assert parsed.structure_source == "none"
    assert all(chunk.section_idx is None for chunk in parsed.chunks)
    assert all(chunk.heading_path is None for chunk in parsed.chunks)
    assert [chunk.content for chunk in parsed.chunks] == [chunk.content for chunk in today]
    assert [chunk.page_number for chunk in parsed.chunks] == [
        chunk.page_number for chunk in today
    ]


def test_pdf_with_no_text_logs_scanned_file(tmp_path):
    """每页平均字符数 < 20 时记一条 `file_looks_scanned`，但不拒收、不报错。"""
    import pymupdf as fitz
    import structlog

    path = tmp_path / "scan.pdf"
    doc = fitz.open()
    for _ in range(3):
        doc.new_page()  # 空白页 = 没有文本层，就是扫描件的形状
    doc.save(str(path))
    doc.close()

    with structlog.testing.capture_logs() as logs:
        parsed = PDFParser().parse(str(path))

    assert parsed.structure_source == SOURCE_NONE
    scanned = [entry for entry in logs if entry["event"] == "file_looks_scanned"]
    assert len(scanned) == 1, [entry["event"] for entry in logs]
    assert scanned[0]["chars_per_page"] == 0.0
