"""文档分块行为：切分后必须覆盖全文，不能丢内容。

接缝 = DocxParser.parse() 返回的 chunks（用户可见的"哪些内容进了知识库"）。
"""
from pathlib import Path

import pytest
from docx import Document

from parsers.docx_parser import DocxParser

FIXTURE = Path(__file__).parent / "fixtures" / "os-ch3-scheduling.docx"


@pytest.fixture(scope="module")
def chunks():
    if not FIXTURE.exists():
        pytest.skip(f"缺少测试素材 {FIXTURE}")
    return DocxParser().parse(str(FIXTURE)).chunks


def test_every_section_heading_survives_chunking(chunks):
    """每个小节标题都必须落在某个切片里，否则该节内容在检索时永远不可达。"""
    headings = [
        "3.1 进程调度的基本概念",
        "3.2 先来先服务 FCFS",
        "3.3 短作业优先 SJF 与 SRTF",
        "3.4 时间片轮转 RR",
        "3.5 优先级调度与多级反馈队列",
        "3.6 上下文切换的开销",
        "3.7 本章要点回顾",
    ]
    joined = "\n".join(c.content for c in chunks)
    missing = [h for h in headings if h not in joined]
    assert not missing, f"这些小节标题在分块后丢失：{missing}"


def test_no_paragraph_is_dropped(chunks):
    """逐段核对：原文档的每一段都必须能在某个切片中找到，不允许静默跳过。"""
    doc = Document(str(FIXTURE))
    paragraphs = [p.text.strip() for p in doc.paragraphs if p.text.strip()]

    joined = "\n".join(c.content for c in chunks)
    # 切片会在段落边界切，段落本身可能被换行/空白影响，按前 40 字做锚点
    missing = []
    for p in paragraphs:
        anchor = p[:40]
        if anchor not in joined:
            missing.append(anchor)
    assert not missing, f"这些段落内容在分块后丢失：{missing}"


def test_chunks_are_not_pathologically_small(chunks):
    """切片不应碎成小片——碎片会让向量检索命中无意义的短文本。"""
    tiny = [c for c in chunks if len(c.content) < 100]
    assert not tiny, f"出现 {len(tiny)} 个过短切片：{[c.content[:30] for c in tiny]}"


def test_chunk_indexes_are_sequential(chunks):
    """切片序号必须连续递增，否则下游按序号重建顺序会错。"""
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))


# 只依赖内存替身 / 纯函数，不连 PostgreSQL、Redis 或外部 LLM
pytestmark = pytest.mark.unit
