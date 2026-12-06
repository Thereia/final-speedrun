
from __future__ import annotations

from modules.chat.service import _as_json_value, _heal_sources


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
    assert _as_json_value("{不是 JSON") == "{不是 JSON"


def test_heal_sources_works_on_the_parsed_list():
    sources, fixed = _heal_sources(
        _as_json_value('[{"doc_title": "讲义.pdf", "file_id": null}]'),
        {"讲义.pdf": "f-1"},
        set(),
    )
    assert fixed == 1
    assert sources == [{"doc_title": "讲义.pdf", "file_id": "f-1"}]
