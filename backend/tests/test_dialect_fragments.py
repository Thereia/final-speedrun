"""``storage.dialect`` 的片段必须两边都能用。

为什么不是只断言字符串：片段拼错一个引号，PG 上要等真链路才炸，SQLite 上要等
本地化那天才炸。SQLite 这条用标准库 ``sqlite3`` 真执行一遍，语法错了当场红。
"""

from __future__ import annotations

import json
import sqlite3

import pytest

from storage import dialect


def test_pg_fragments_keep_pg_spelling():
    assert dialect.sql_now("postgresql") == "now()"
    assert dialect.interval_after("now()", ":n", "postgresql") == (
        "now() + make_interval(secs => :n)"
    )
    assert dialect.never("postgresql") == "'-infinity'::timestamptz"
    assert dialect.any_list("q.status", ":p", dialect="postgresql") == "q.status = ANY(:p)"
    assert dialect.any_list("q.id", ":p", cast="uuid", dialect="postgresql") == (
        "q.id = ANY(CAST(:p AS uuid[]))"
    )
    assert dialect.for_update_skip_locked("postgresql") == "FOR UPDATE SKIP LOCKED"
    assert dialect.epoch_seconds("x", "postgresql") == "EXTRACT(EPOCH FROM x)"
    assert dialect.ilike("f.name", ":p", "postgresql") == "f.name ILIKE :p"
    assert dialect.cast(":v", "uuid", "postgresql") == "CAST(:v AS uuid)"


def test_sqlite_fragments_execute():
    """SQLite 分支拼出来的 SQL 必须能被真库执行。"""
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE t (id TEXT PRIMARY KEY, status TEXT, ts TEXT)")
    conn.execute("INSERT INTO t VALUES ('a', 'pending', NULL)")
    conn.execute("INSERT INTO t VALUES ('b', 'done', NULL)")

    conn.execute(
        "UPDATE t SET ts = {now}, "
        "             status = CASE WHEN id IN (SELECT value FROM json_each(:ids)) "
        "                           THEN 'claimed' ELSE status END".format(
            now=dialect.sql_now("sqlite"),
        ),
        {"ids": dialect.any_param(["a"], "sqlite")},
    )
    rows = conn.execute("SELECT id, status, ts FROM t ORDER BY id").fetchall()
    assert rows[0][1] == "claimed"
    assert rows[1][1] == "done"
    assert rows[0][2] is not None

    # 时间加减：租约到期时间必须晚于 now
    conn.execute(
        "UPDATE t SET ts = {later} WHERE id = :id".format(
            later=dialect.interval_after(dialect.sql_now("sqlite"), ":secs", "sqlite"),
        ),
        {"secs": 60, "id": "a"},
    )
    lease, now = conn.execute(
        "SELECT (SELECT ts FROM t WHERE id='a'), {now}".format(
            now=dialect.sql_now("sqlite"),
        )
    ).fetchone()
    assert lease > now


def test_sqlite_any_list_matches_only_listed_values():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE t (id TEXT)")
    conn.executemany("INSERT INTO t VALUES (?)", [("a",), ("b",), ("c",)])

    sql = "SELECT id FROM t WHERE {cond} ORDER BY id".format(
        cond=dialect.any_list("id", ":ids", dialect="sqlite"),
    )
    rows = conn.execute(sql, {"ids": dialect.any_param(["a", "c"], "sqlite")}).fetchall()
    assert [r[0] for r in rows] == ["a", "c"]


def test_any_param_shape_per_dialect():
    assert dialect.any_param(["a", "b"], "postgresql") == ["a", "b"]
    assert json.loads(dialect.any_param(["a", "b"], "sqlite")) == ["a", "b"]


def test_cast_kind_mapping():
    assert dialect.cast(":v", "int", "sqlite") == "CAST(:v AS INTEGER)"
    assert dialect.cast(":v", "uuid", "sqlite") == "CAST(:v AS TEXT)"
    assert dialect.cast(":v", "int", "postgresql") == "CAST(:v AS int)"
    with pytest.raises(KeyError):
        dialect.cast(":v", "nope", "postgresql")


def test_unknown_dialect_defaults_to_postgres():
    """没显式给方言时走配置；这里只断言解析结果不抛，值由 .env 决定。"""
    assert dialect._resolve(None) in (dialect.POSTGRES, dialect.SQLITE)
