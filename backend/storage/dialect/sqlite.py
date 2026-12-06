
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Sequence

_CAST_TYPES = {
    "text": "TEXT",
    "int": "INTEGER",
    "uuid": "TEXT",
    "bool": "INTEGER",
    "json": "TEXT",
    "ts": "TEXT",
    "numeric": "REAL",
}


def sql_now() -> str:
    return "strftime('%Y-%m-%d %H:%M:%f', 'now')"


def interval_after(base: str, seconds_param: str) -> str:
    return f"datetime({base}, '+' || {seconds_param} || ' seconds')"


def sql_now_minus_interval(seconds_param: str) -> str:
    return f"datetime('now', '-' || {seconds_param} || ' seconds')"


def sql_now_minus(seconds: int) -> str:
    return f"datetime('now', '-{int(seconds)} seconds')"


def never() -> str:
    return "'0001-01-01 00:00:00'"


def any_list(column: str, param: str, cast: str | None = None) -> str:
    return f"{column} IN (SELECT value FROM json_each({param}))"


def any_param(values: Sequence[Any]) -> Any:
    return json.dumps([_scalar(v) for v in values])


def _scalar(value: Any) -> Any:
    if isinstance(value, uuid.UUID):
        return value.hex
    if isinstance(value, str):
        try:
            return uuid.UUID(value).hex
        except ValueError:
            return value
    return value


def uuid_param(value: uuid.UUID | str) -> str:
    if isinstance(value, str):
        value = uuid.UUID(value)
    return value.hex


def dt_param(value: datetime) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def for_update_skip_locked() -> str:
    return ""


def epoch_seconds(column: str) -> str:
    return f"strftime('%s', {column})"


def ilike(column: str, param: str) -> str:
    return f"LOWER({column}) LIKE LOWER({param})"


def greatest(left: str, right: str) -> str:
    return f"MAX({left}, {right})"


def cast(expr: str, kind: str) -> str:
    return f"CAST({expr} AS {_CAST_TYPES[kind]})"


def trim_chars() -> str:
    return "' '||char(9)||char(10)||char(11)||char(12)||char(13)"


def has_text(column: str) -> str:
    return f"trim({column}, {trim_chars()}) <> ''"


def json_array_contains(column: str, value: str) -> str:
    return f"EXISTS (SELECT 1 FROM json_each({column}) v WHERE v.value = {value})"


def json_array_append(column: str, value: str) -> str:
    return f"json_insert({column}, '$[#]', {value})"


def advisory_xact_lock(param: str = ":key") -> str:
    return "SELECT 1"


def pick_one_per(source: str, columns: str, partition_by: str, order_by: str) -> str:
    return (
        f"SELECT {columns} FROM ("
        f"SELECT {source}.*, "
        f"ROW_NUMBER() OVER (PARTITION BY {partition_by} ORDER BY {order_by}) AS _pick "
        f"FROM {source}"
        f") _picked WHERE _pick = 1 ORDER BY {partition_by}, {order_by}"
    )
