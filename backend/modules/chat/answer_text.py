
from __future__ import annotations

import re

_OPTION_PREFIX = re.compile(
    r"^(?:"
    r"[（(]?[A-Za-z1-9①-⑳][）)．.、:：]\s*"
    r"|[①-⑳]\s*"
    r")"
)

_QUESTION_PREFIX = re.compile(
    r"^(?:"
    r"第\s*[0-9]+\s*题\s*[、.．:：]?\s*"
    r"|[（(]\s*(?:[0-9]+|[一二三四五六七八九十]+)\s*[)）]\s*"
    r"|[0-9]+\s*[、.．)）:：]\s*"
    r"|[一二三四五六七八九十]+\s*[、.．:：]\s*"
    r")"
)

_FULLWIDTH = {code: code - 0xFEE0 for code in range(0xFF01, 0xFF5F)}
_FULLWIDTH[0x3000] = 0x20


def _to_halfwidth(text: str) -> str:
    return text.translate(_FULLWIDTH)


def _squeeze(text: str) -> str:
    return re.sub(r"[\W_]+", "", text).casefold()


def strip_option_prefix(text: str) -> str:
    return _OPTION_PREFIX.sub("", text or "", count=1)


def strip_question_prefix(text: str) -> str:
    return _QUESTION_PREFIX.sub("", text or "", count=1)


def normalize_answer(text: str | None) -> str:
    return _squeeze(_to_halfwidth(strip_option_prefix(text or "")))


def normalize_question(text: str | None) -> str:
    return _squeeze(_to_halfwidth(strip_question_prefix(text or "")))
