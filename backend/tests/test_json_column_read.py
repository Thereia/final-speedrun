"""JSON 列读回来是字符串时的兜底。

真实故障（2026-12-04 在本地模式里踩到）：聊过一轮带 `sources` 的问答之后，再打开
那个笔记本，`GET …/messages` 直接 500。原因是 `messages.sources` 走原始 SQL 读回来
是**字符串**（SQLite 没有 jsonb，`CAST(? AS json)` 等于原样存文本），而
`_heal_sources` 把它当列表遍历，于是对每个字符调 `.get`。

这条用例只钉住那一步：字符串进、列表出，坏 JSON 原样返回（不让历史整体炸掉）。
"""

from __future__ import annotations

from services.chat_service import _as_json_value, _heal_sources


def test_json_string_becomes_list():
    raw = '[{"number": 1, "doc_title": "讲义.pdf", "file_id": null}]'
    assert _as_json_value(raw) == [
        {"number": 1, "doc_title": "讲义.pdf", "file_id": None}
    ]


def test_already_parsed_value_passes_through():
    value = [{"number": 1}]
    assert _as_json_value(value) is value
    assert _as_json_value(None) is None


def test_broken_json_is_returned_as_is():
    """坏数据不该让整本笔记本的历史打不开：原样返回，由上层决定怎么显示。"""
    assert _as_json_value("{不是 JSON") == "{不是 JSON"


def test_heal_sources_works_on_the_parsed_list():
    sources, fixed = _heal_sources(
        _as_json_value('[{"doc_title": "讲义.pdf", "file_id": null}]'),
        {"讲义.pdf": "f-1"},
        set(),
    )
    assert fixed == 1
    assert sources == [{"doc_title": "讲义.pdf", "file_id": "f-1"}]
