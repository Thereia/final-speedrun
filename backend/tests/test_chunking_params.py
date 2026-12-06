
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

    def parse(self, file_path: str):
        raise NotImplementedError

CHUNK_SIZE = BaseParser.CHUNK_SIZE
MIN_CHUNK_SIZE = BaseParser.MIN_CHUNK_SIZE
HARD_SPLIT_OVERLAP = BaseParser.HARD_SPLIT_OVERLAP

BOUNDARY_LEVELS = {SPLIT_PARAGRAPH, SPLIT_NEWLINE, SPLIT_SENTENCE, SPLIT_END}

SENTENCE = "进程调度决定下一个获得处理器的进程这一句话用来测试切点位置。"


def _paragraphs(count: int, sentences_per_paragraph: int = 4) -> str:
    return "\n\n".join(
        "".join(SENTENCE for _ in range(sentences_per_paragraph)) for _ in range(count)
    )


def _split(text: str):
    return _Splitter()._split_text(text)




def test_chunk_size_never_exceeds_the_limit():
    chunks = _split(_paragraphs(6))
    assert len(chunks) > 1
    assert max(len(c.content) for c in chunks) <= CHUNK_SIZE


def test_no_fragment_shorter_than_minimum_except_the_tail():
    chunks = _split(_paragraphs(6))
    fragments = [
        chunk.content[:20] for chunk in chunks[:-1] if len(chunk.content) < MIN_CHUNK_SIZE
    ]
    assert not fragments




def test_every_chunk_ends_at_a_sentence_or_paragraph_boundary():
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
    text = "啊" * 388 + "。\n\n" + SENTENCE * 4

    chunks = _split(text)

    assert chunks[0].metadata["split_level"] == SPLIT_PARAGRAPH
    assert chunks[0].content == "啊" * 388 + "。"


def test_hard_cut_only_when_there_is_no_separator_at_all():
    text = "啊" * 900

    chunks = _split(text)

    levels = [chunk.metadata["split_level"] for chunk in chunks]
    assert SPLIT_HARD in levels
    assert levels[-1] == SPLIT_END
    for chunk in chunks[:-1]:
        assert chunk.metadata["split_level"] == SPLIT_HARD
        assert len(chunk.content) == CHUNK_SIZE

    joined = "".join(chunk.content for chunk in chunks)
    assert len(joined) == len(text) + HARD_SPLIT_OVERLAP * (len(chunks) - 1)


def test_clause_level_is_used_before_hard_cut_and_labelled():
    text = ("只有逗号没有句号的一段话" + "，") * 80

    chunks = _split(text)

    assert chunks[0].metadata["split_level"] == SPLIT_CLAUSE
    assert chunks[0].content.endswith("，")
    assert SPLIT_HARD not in [chunk.metadata["split_level"] for chunk in chunks]
