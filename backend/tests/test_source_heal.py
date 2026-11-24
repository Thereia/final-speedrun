# -*- coding: utf-8 -*-
"""历史消息 sources 的 file_id 修复：按文件名在笔记本内重新对齐。"""

from services.chat_service import _heal_sources


def test_stale_file_id_is_replaced_by_name():
    sources = [{"doc_title": "讲义.pdf", "file_id": "dead-id"}]
    healed, fixed = _heal_sources(sources, {"讲义.pdf": "live-id"}, {"live-id"})
    assert fixed == 1
    assert healed[0]["file_id"] == "live-id"


def test_valid_file_id_is_kept():
    sources = [{"doc_title": "讲义.pdf", "file_id": "live-id"}]
    healed, fixed = _heal_sources(sources, {"讲义.pdf": "other-id"}, {"live-id"})
    assert fixed == 0
    assert healed[0]["file_id"] == "live-id"


def test_missing_file_id_filled_from_name():
    sources = [{"doc_title": "试卷.pdf", "file_id": None}]
    healed, fixed = _heal_sources(sources, {"试卷.pdf": "live-id"}, {"live-id"})
    assert fixed == 1
    assert healed[0]["file_id"] == "live-id"


def test_unknown_name_is_left_alone():
    sources = [{"doc_title": "已删除.pdf", "file_id": "dead-id"}]
    healed, fixed = _heal_sources(sources, {"讲义.pdf": "live-id"}, {"live-id"})
    assert fixed == 0
    assert healed[0]["file_id"] == "dead-id"


def test_none_sources_pass_through():
    healed, fixed = _heal_sources(None, {}, set())
    assert healed is None
    assert fixed == 0
