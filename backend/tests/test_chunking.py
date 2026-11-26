"""文档分块行为：切分后必须覆盖全文，不能丢内容。

接缝 = `DocxParser.parse()` 返回的 chunks（用户可见的"哪些内容进了知识库"）。

改造后的两条口径变了，这里跟着钉住：

- **标题行不进正文块**，只进 `heading_path`。所以「标题还在不在」看 `heading_path`，
  不是看 `content`（旧版断言的是后者）。
- **块不跨节**：一个块只属于一个 `section_idx`。所以「哪段文字丢了」要按节核，
  把整份拼起来核会掩盖「A 节的内容被塞进 B 节」这种错位。
"""
from collections import defaultdict
from pathlib import Path

import pytest

from parsers.docx_parser import DocxParser
from parsers.structure import extract_docx_sections

FIXTURE = Path(__file__).parent / "fixtures" / "os-ch3-scheduling.docx"

HEADINGS = [
    "操作系统 第 3 章 进程调度",
    "3.1 进程调度的基本概念",
    "3.2 先来先服务 FCFS",
    "3.3 短作业优先 SJF 与 SRTF",
    "3.4 时间片轮转 RR",
    "3.5 优先级调度与多级反馈队列",
    "3.6 上下文切换的开销",
    "3.7 本章要点回顾",
]


@pytest.fixture(scope="module")
def parsed():
    if not FIXTURE.exists():
        pytest.skip(f"缺少测试素材 {FIXTURE}")
    return DocxParser().parse(str(FIXTURE))


@pytest.fixture(scope="module")
def chunks(parsed):
    return parsed.chunks


def _squash(text: str) -> str:
    """去掉全部空白再比：切块会 strip 边界，换行也会被合并。"""
    return "".join(text.split())


def test_every_section_heading_survives_chunking(chunks):
    """每个小节标题都必须落在某个块的 heading_path 里。

    标题行本身不进正文块（它只进 heading_path），所以标题丢了不会让任何一块变空，
    只会让那一节的内容在检索结果里没有出处——这种丢法比丢正文更难发现。
    """
    paths = [c.heading_path or "" for c in chunks]
    missing = [h for h in HEADINGS if not any(h in path for path in paths)]
    assert not missing, f"这些小节标题在分块后丢失：{missing}"


def test_no_content_is_dropped(parsed):
    """逐节核对：每一节的正文都必须完整落在**属于这一节**的块里。

    不是「在整份拼接结果里能找到」——那样查不出内容被搬到别的节。
    """
    structure = extract_docx_sections(str(FIXTURE))
    by_section = defaultdict(list)
    for chunk in parsed.chunks:
        by_section[chunk.section_idx].append(chunk.content)

    for section in structure.sections:
        actual = _squash("".join(by_section[section.index]))
        assert actual == _squash(section.text), (
            f"第 {section.index} 节的正文与它的块对不上：{section.heading_path}"
        )


def test_chunks_do_not_cross_sections(parsed):
    """一个块只能属于一个节：每节的块拼起来必须正好等于这一节。"""
    structure = extract_docx_sections(str(FIXTURE))
    assert len(structure.sections) >= 8

    by_section = defaultdict(list)
    for chunk in parsed.chunks:
        assert chunk.section_idx is not None
        by_section[chunk.section_idx].append(chunk)

    # 每个 section_idx 都在结构里存在，没有块挂在不存在的节上
    assert set(by_section) <= {section.index for section in structure.sections}
    # 每一节都至少有一个块（否则这一节的内容不可达）
    assert set(by_section) == {section.index for section in structure.sections}


def test_chunks_are_not_pathologically_small(chunks):
    """同一节里，除最后一块之外都必须够长。

    最后一块短是正常的（一节 850 字时第二块只有 50 字），那不是「切碎了」，
    是这一节的长度除不尽。真正的碎片是「中间还插着一块不足 120 字的」。
    """
    by_section = defaultdict(list)
    for chunk in chunks:
        by_section[chunk.section_idx].append(chunk)

    tiny = [
        chunk.content[:30]
        for pieces in by_section.values()
        for chunk in pieces[:-1]
        if len(chunk.content) < DocxParser.MIN_CHUNK_SIZE
    ]
    assert not tiny, f"出现 {len(tiny)} 个被切碎的中间块：{tiny}"


def test_chunk_indexes_are_sequential(chunks):
    """切片序号必须连续递增，否则下游按序号重建顺序会错。"""
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))


# 只依赖内存替身 / 纯函数，不连 PostgreSQL、Redis 或外部 LLM
pytestmark = pytest.mark.unit
