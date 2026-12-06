import pytest
from datetime import datetime, timezone

from modules.chat.service import _iso


def test_naive_utc_gets_timezone_marker():
    assert _iso(datetime(2026, 11, 17, 14, 33)) == "2026-11-17T14:33:00+00:00"


def test_aware_datetime_is_preserved():
    aware = datetime(2026, 11, 17, 14, 33, tzinfo=timezone.utc)
    assert _iso(aware) == "2026-11-17T14:33:00+00:00"


def test_none_stays_none():
    assert _iso(None) is None


def test_serialized_value_round_trips_to_same_instant():
    naive_utc = datetime(2026, 11, 17, 14, 33)
    text = _iso(naive_utc)

    parsed = datetime.fromisoformat(text)
    assert parsed.tzinfo is not None, "序列化结果没有时区标记，前端会按本地时间解析"
    assert parsed.astimezone(timezone.utc).replace(tzinfo=None) == naive_utc


pytestmark = pytest.mark.unit
