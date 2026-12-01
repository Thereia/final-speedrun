"""本地模式下两种「形状」的出口：时间与 id。

SQLite 没有时间类型和 uuid 类型，``text()`` 查询回来都是文本；PG 回来是 datetime
与 UUID。这两个函数是出口，测它们等价于测「两种库给前端的东西一样」。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from domain import uuid_text
from services.time_text import to_iso


def test_to_iso_keeps_datetime_behavior():
    aware = datetime(2026, 12, 1, 10, 30, 0, 123456, tzinfo=timezone.utc)
    naive = datetime(2026, 12, 1, 10, 30, 0, 123456)
    assert to_iso(aware) == "2026-12-01T10:30:00.123456+00:00"
    # naive 当 UTC：项目里存的就是 naive UTC，出口补时区标记
    assert to_iso(naive) == "2026-12-01T10:30:00.123456+00:00"


def test_to_iso_parses_sqlite_text():
    assert to_iso("2026-12-01 10:30:00.123456") == "2026-12-01T10:30:00.123456+00:00"
    assert to_iso("2026-12-01 10:30:00") == "2026-12-01T10:30:00+00:00"


def test_to_iso_passes_unknown_text_through():
    assert to_iso("not a timestamp") == "not a timestamp"
    assert to_iso(None) is None


def test_uuid_text_accepts_both_shapes():
    value = uuid.uuid4()
    assert uuid_text(value) == str(value)
    assert uuid_text(value.hex) == str(value)
    assert uuid_text(str(value)) == str(value)
    assert uuid_text(None) is None
