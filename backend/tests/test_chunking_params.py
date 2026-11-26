"""切块参数与切点对齐：上限 400、最小 120、重叠 0，右边界落在分隔符之后。

为什么单独一个文件：这些断言全都是「同一段文本切完之后，每一刀落在哪里」，
与文件格式无关。格式端到端（TXT / Markdown / DOCX / PDF）在
`test_parsers_formats.py`，那边管的是「文件进得来、来源标对了」。

接缝 = `BaseParser._split_text` 返回的 `metadata["split_level"]`——它说明每一刀的
右边界是靠哪一级分隔符定的，`hard` 表示逐字符硬切。
"""

import pytest

from parsers.base import (
    SPLIT_CLAUSE,
    SPLIT_END,
    SPLIT_HARD,
    SPLIT_NEWLINE,
    SPLIT_PARAGRAPH,
    SPLIT_SENTENCE,
    BaseParser,
)

pytestmark = pytest.mark.unit


class _Splitter(BaseParser):
    """只需要切块能力的最小解析器——这些用例不碰任何文件格式。"""

    def parse(self, file_path: str):
        raise NotImplementedError

# 参数从实现里读，不在测试里再抄一遍数字：抄一遍就多了两处要改的地方
CHUNK_SIZE = BaseParser.CHUNK_SIZE
MIN_CHUNK_SIZE = BaseParser.MIN_CHUNK_SIZE
HARD_SPLIT_OVERLAP = BaseParser.HARD_SPLIT_OVERLAP

# 分隔符阶梯里「算切在句/段边界」的那几档
BOUNDARY_LEVELS = {SPLIT_PARAGRAPH, SPLIT_NEWLINE, SPLIT_SENTENCE, SPLIT_END}

SENTENCE = "进程调度决定下一个获得处理器的进程这一句话用来测试切点位置。"


def _paragraphs(count: int, sentences_per_paragraph: int = 4) -> str:
    """造一份「有段落、有句号」的中文长文。"""
    return "\n\n".join(
        "".join(SENTENCE for _ in range(sentences_per_paragraph)) for _ in range(count)
    )


def _split(text: str):
    return _Splitter()._split_text(text)


# --------------------------------------------------------------------------
# 参数
# --------------------------------------------------------------------------


def test_chunk_size_never_exceeds_the_limit():
    """没有任何一块超过 400 字（含硬切）。"""
    chunks = _split(_paragraphs(6))
    assert len(chunks) > 1
    assert max(len(c.content) for c in chunks) <= CHUNK_SIZE


def test_no_fragment_shorter_than_minimum_except_the_tail():
    """除最后一块外，任何一块都不短于 120 字。

    短于 120 的中间块就是「碎片」：向量检索命中它，返回的却是半句话。
    """
    chunks = _split(_paragraphs(6))
    fragments = [
        chunk.content[:20] for chunk in chunks[:-1] if len(chunk.content) < MIN_CHUNK_SIZE
    ]
    assert not fragments


# --------------------------------------------------------------------------
# 右边界对齐
# --------------------------------------------------------------------------


def test_every_chunk_ends_at_a_sentence_or_paragraph_boundary():
    """正常中文长文：每一刀的右边界都落在句末或段末，**没有一刀是硬切的**。

    0 重叠下切在句子中间是最贵的错误——那半句里没有完整答案，检索命中它等于假命中。
    """
    chunks = _split(_paragraphs(6))

    hard = [
        chunk.content[-20:]
        for chunk in chunks
        if chunk.metadata["split_level"] == SPLIT_HARD
    ]
    assert not hard, f"正常长文里出现了硬切：{hard}"

    for chunk in chunks:
        level = chunk.metadata["split_level"]
        assert level in BOUNDARY_LEVELS, f"右边界落在标点之外：{level} / {chunk.content[-20:]}"
        if level == SPLIT_SENTENCE:
            assert chunk.content[-1] in SPLIT_SENTENCE, chunk.content[-20:]


def test_long_paragraph_with_only_periods_splits_at_periods_and_keeps_every_char():
    """一段 1200 字、只有句号没有换行的文本。

    这是最容易翻车的形状：没有段落边界可退，只能靠句号。断言两件事——
    每块都在句号处结束，且拼起来逐字等于原文（不丢字、不重字）。
    """
    text = SENTENCE * 44
    assert len(text) >= 1200

    chunks = _split(text)
    assert len(chunks) > 1

    for chunk in chunks:
        assert chunk.content.endswith("。"), chunk.content[-20:]
        assert len(chunk.content) <= CHUNK_SIZE
        assert len(chunk.content) >= MIN_CHUNK_SIZE or chunk is chunks[-1]

    assert "".join(chunk.content for chunk in chunks) == text


def test_paragraph_break_is_preferred_over_hard_cut():
    """窗口里有段末时切在段末，哪怕整段没有句号。"""
    text = "啊" * 388 + "。\n\n" + SENTENCE * 4

    chunks = _split(text)

    assert chunks[0].metadata["split_level"] == SPLIT_PARAGRAPH
    assert chunks[0].content == "啊" * 388 + "。"


def test_hard_cut_only_when_there_is_no_separator_at_all():
    """整段没有任何标点也没有换行：只能逐字符硬切，并在 metadata 里标出来。

    标出来的用处是能统计「多少块是硬切的」——硬切块是唯一带重叠的块，也是唯一
    可能在句子中间断开的块，做检索评测时要单独看它们。
    """
    text = "啊" * 900

    chunks = _split(text)

    levels = [chunk.metadata["split_level"] for chunk in chunks]
    assert SPLIT_HARD in levels
    assert levels[-1] == SPLIT_END
    for chunk in chunks[:-1]:
        assert chunk.metadata["split_level"] == SPLIT_HARD
        assert len(chunk.content) == CHUNK_SIZE

    # 硬切是唯一保留重叠的情形：下一块的起点回退了 50 字，所以拼起来比原文长
    joined = "".join(chunk.content for chunk in chunks)
    assert len(joined) == len(text) + HARD_SPLIT_OVERLAP * (len(chunks) - 1)


def test_clause_level_is_used_before_hard_cut_and_labelled():
    """只有逗号没有句号时，切在逗号之后并标成 `，`——不是硬切，也不是句末。"""
    text = ("只有逗号没有句号的一段话" + "，") * 80

    chunks = _split(text)

    assert chunks[0].metadata["split_level"] == SPLIT_CLAUSE
    assert chunks[0].content.endswith("，")
    assert SPLIT_HARD not in [chunk.metadata["split_level"] for chunk in chunks]
