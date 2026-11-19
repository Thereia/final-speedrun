"""服务端时间必须带时区标记，否则前端按本地解析会差 8 小时。

背景：数据库里存的是 naive UTC（`datetime.utcnow()`），如果直接 `isoformat()`
得到 `2026-11-17T14:33:00`——没有时区信息。前端 `new Date('2026-11-17T14:33:00')`
按**本地时区**解析，于是会话列表显示 14:33，而真实本地时间是 22:33。

更迷惑的是：前端自己生成的消息时间是对的（`new Date().toISOString()` 带 `Z`），
所以同一屏里会出现两种时间并存——只有从后端读回来的那些是错的。
"""
import pytest
from datetime import datetime, timezone

from services.chat_service import _iso


def test_naive_utc_gets_timezone_marker():
    """naive 时间按 UTC 解释，序列化后必须带 +00:00。"""
    assert _iso(datetime(2026, 11, 17, 14, 33)) == "2026-11-17T14:33:00+00:00"


def test_aware_datetime_is_preserved():
    """已经是 aware 的时间不应被改写时区。"""
    aware = datetime(2026, 11, 17, 14, 33, tzinfo=timezone.utc)
    assert _iso(aware) == "2026-11-17T14:33:00+00:00"


def test_none_stays_none():
    assert _iso(None) is None


def test_serialized_value_round_trips_to_same_instant():
    """核心断言：前端按 ISO 解析出来的时刻，应当等于真实 UTC 时刻。"""
    naive_utc = datetime(2026, 11, 17, 14, 33)
    text = _iso(naive_utc)

    parsed = datetime.fromisoformat(text)
    assert parsed.tzinfo is not None, "序列化结果没有时区标记，前端会按本地时间解析"
    assert parsed.astimezone(timezone.utc).replace(tzinfo=None) == naive_utc


# 只依赖内存替身 / 纯函数，不连 PostgreSQL、Redis 或外部 LLM
pytestmark = pytest.mark.unit
