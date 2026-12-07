
from __future__ import annotations

import uuid

import pytest

from modules.chat.agent import events

pytestmark = pytest.mark.unit


def test_sources_carry_file_id_and_page_number():
    file_id = uuid.uuid4()
    frame = events.sources(
        [
            {
                "number": 1,
                "doc_title": "操作系统讲义",
                "chunk_index": 2,
                "score": 0.91234,
                "content": "时间片轮转让每个进程轮流使用 CPU",
                "file_id": file_id,
                "page_number": 7,
            }
        ]
    )

    assert frame["type"] == "sources"
    assert frame["sources"] == [
        {
            "number": 1,
            "doc_title": "操作系统讲义",
            "chunk_index": 2,
            "score": 0.9123,
            "content": "时间片轮转让每个进程轮流使用 CPU",
            "file_id": str(file_id),
            "page_number": 7,
        }
    ]
    assert "file_id" in events.SOURCE_FIELDS
    assert "page_number" in events.SOURCE_FIELDS


def test_sources_keep_page_number_none_for_docx():
    frame = events.sources(
        [
            {
                "doc_title": "调度讲义.docx",
                "chunk_index": 0,
                "score": 0.53,
                "content": "进程调度的目标是公平与吞吐",
                "file_id": "",
                "page_number": None,
            }
        ]
    )

    row = frame["sources"][0]
    assert row["page_number"] is None
    assert row["file_id"] is None


def test_sources_tolerate_legacy_rows_without_new_fields():
    frame = events.sources(
        [{"doc_title": "旧数据", "chunk_index": 0, "score": 0.1, "content": "正文"}]
    )

    row = frame["sources"][0]
    assert row["file_id"] is None
    assert row["page_number"] is None
    assert set(row) == set(events.SOURCE_FIELDS)
