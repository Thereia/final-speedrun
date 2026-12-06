
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Sequence

_CAST_TYPES = {
    "text": "text",
    "int": "int",
    "uuid": "uuid",
    "bool": "boolean",
    "json": "jsonb",
    "ts": "timestamptz",
    "numeric": "numeric",
}


def sql_now() -> str:
    return "now()"


def interval_after(base: str, seconds_param: str) -> str:
    return f"{base} + make_interval(secs => {seconds_param})"


def sql_now_minus_interval(seconds_param: str) -> str:
    return f"now() - make_interval(secs => {seconds_param})"


def sql_now_minus(seconds: int) -> str:
    return f"now() - interval '{int(seconds)} second'"


def never() -> str:
    return "'-infinity'::timestamptz"


def any_list(column: str, param: str, cast: str | None = None) -> str:
    if cast:
        return f"{column} = ANY(CAST({param} AS {cast}[]))"
    return f"{column} = ANY({param})"


def any_param(values: Sequence[Any]) -> Any:
    return list(values)


def uuid_param(value: uuid.UUID | str) -> uuid.UUID:
    if isinstance(value, str):
        return uuid.UUID(value)
    return value


def dt_param(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def for_update_skip_locked() -> str:
    return "FOR UPDATE SKIP LOCKED"


def epoch_seconds(column: str) -> str:
    return f"EXTRACT(EPOCH FROM {column})"


def ilike(column: str, param: str) -> str:
    return f"{column} ILIKE {param}"


def greatest(left: str, right: str) -> str:
    return f"GREATEST({left}, {right})"


def cast(expr: str, kind: str) -> str:
    return f"CAST({expr} AS {_CAST_TYPES[kind]})"


def trim_chars() -> str:
    return "E' \\t\\n\\r\\f\\v'"


def has_text(column: str) -> str:
    return f"trim({column}, {trim_chars()}) <> ''"


def json_array_contains(column: str, value: str) -> str:
    return (
        f"EXISTS (SELECT 1 FROM jsonb_array_elements_text({column}) v"
        f" WHERE v = {value})"
    )


def json_array_append(column: str, value: str) -> str:
    return f"{column} || jsonb_build_array({value})"


def advisory_xact_lock(param: str = ":key") -> str:
    return f"SELECT pg_advisory_xact_lock(hashtext({param}))"


def pick_one_per(source: str, columns: str, partition_by: str, order_by: str) -> str:
    return (
        f"SELECT DISTINCT ON ({partition_by}) {columns} FROM {source}"
        f" ORDER BY {partition_by}, {order_by}"
    )
