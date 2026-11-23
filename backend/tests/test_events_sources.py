"""agent/events.py 的 sources 帧映射（纯内存，不连库）。

原文定位靠这一帧往外传两个字段：file_id（配 /files/{fid}/raw 取原件）与
page_number（翻到第几页）。这里钉住三件事：

1. 两个字段确实出现在帧里、类型对（UUID → str、页码 → int）；
2. DOCX 的 page_number 是 None，**不能**被 `or 0` 之类折成 0/1；
3. 只有旧四字段的 row 不会炸，缺失值给 None。
"""

from __future__ import annotations

import uuid

import pytest

from agent import events

pytestmark = pytest.mark.unit


def test_sources_carry_file_id_and_page_number():
    """file_id 转成字符串、page_number 转成 int，其余四个字段口径不变。"""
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
    # 字段名是前端契约的一部分：改名等于让前端静默丢字段
    assert "file_id" in events.SOURCE_FIELDS
    assert "page_number" in events.SOURCE_FIELDS


def test_sources_keep_page_number_none_for_docx():
    """DOCX 没有页概念：page_number 保持 None，不是 0 也不是 1。"""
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
    """只有旧四字段的 row（历史帧 / 别的调用方）不炸，缺失值有确定形状。"""
    frame = events.sources(
        [{"doc_title": "旧数据", "chunk_index": 0, "score": 0.1, "content": "正文"}]
    )

    row = frame["sources"][0]
    # 空串会被调用方拼成 `/files//raw`；缺字段必须是 None 而不是任何「有效值」
    assert row["file_id"] is None
    assert row["page_number"] is None
    assert set(row) == set(events.SOURCE_FIELDS)
