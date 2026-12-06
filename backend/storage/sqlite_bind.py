
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import event
from sqlalchemy.sql.elements import TextClause

_DATETIME_FORMAT = "%Y-%m-%d %H:%M:%S.%f"


def normalise_value(value):
    if isinstance(value, uuid.UUID):
        return value.hex
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).strftime(_DATETIME_FORMAT)
    if isinstance(value, (list, tuple)):
        return [normalise_value(item) for item in value]
    return value


def normalise_params(params):
    if not params:
        return params
    return {key: normalise_value(value) for key, value in params.items()}


def install(engine) -> None:

    @event.listens_for(engine.sync_engine, "before_execute", retval=True)
    def _normalise(conn, clauseelement, multiparams, params, execution_options):
        if not isinstance(clauseelement, TextClause):
            return clauseelement, multiparams, params
        return (
            clauseelement,
            tuple(normalise_params(p) for p in multiparams),
            normalise_params(params),
        )
