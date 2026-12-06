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
    return "".join(text.split())


def test_every_section_heading_survives_chunking(chunks):
    paths = [c.heading_path or "" for c in chunks]
    missing = [h for h in HEADINGS if not any(h in path for path in paths)]
    assert not missing, f"这些小节标题在分块后丢失：{missing}"


def test_no_content_is_dropped(parsed):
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
    structure = extract_docx_sections(str(FIXTURE))
    assert len(structure.sections) >= 8

    by_section = defaultdict(list)
    for chunk in parsed.chunks:
        assert chunk.section_idx is not None
        by_section[chunk.section_idx].append(chunk)

    assert set(by_section) <= {section.index for section in structure.sections}
    assert set(by_section) == {section.index for section in structure.sections}


def test_chunks_are_not_pathologically_small(chunks):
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
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))


pytestmark = pytest.mark.unit
