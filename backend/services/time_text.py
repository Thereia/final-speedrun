"""时间字段序列化：两种库给的形态不同，出口只给一种。

PostgreSQL 的 timestamptz 列走 ``text()`` 查询回来是 ``datetime``；SQLite 没有时间
类型，同一列回来是 ``'YYYY-MM-DD HH:MM:SS.ffffff'`` 文本。上层都按 ``datetime``
写（``value.isoformat()``），到 SQLite 就炸。

这里收口：``datetime`` 原样格式化（naive 当 UTC，与项目其他地方的约定一致），
``str`` 先解析再格式化，解析不了的原样返回（不是我们写进去的格式，别猜）。
"""

from __future__ import annotations

from datetime import datetime, timezone

_FORMATS = ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S")


def to_iso(value: datetime | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        parsed = _parse(value)
        if parsed is None:
            return value
        value = parsed
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def _parse(text: str) -> datetime | None:
    for fmt in _FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None
