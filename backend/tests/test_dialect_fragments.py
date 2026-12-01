"""两份方言实现必须都对。

拆成两个文件之后，``storage/dialect/__init__.py`` 在导入时只会选一份。所以这里不能
用「切换当前方言」的方式测，而是**直接导入两个子模块**，各自断言 + 各自真执行一遍。

SQLite 那份用标准库 ``sqlite3`` 跑真语句：片段拼错一个引号，PG 上要等真链路才炸，
SQLite 上要等本地化那天才炸。这里当场红。
"""

from __future__ import annotations

import json
import sqlite3

import pytest

from storage.dialect import postgres, sqlite


def test_postgres_fragments_keep_pg_spelling():
    assert postgres.sql_now() == "now()"
    assert postgres.interval_after("now()", ":n") == "now() + make_interval(secs => :n)"
    assert postgres.never() == "'-infinity'::timestamptz"
    assert postgres.any_list("q.status", ":p") == "q.status = ANY(:p)"
    assert postgres.any_list("q.id", ":p", cast="uuid") == "q.id = ANY(CAST(:p AS uuid[]))"
    assert postgres.for_update_skip_locked() == "FOR UPDATE SKIP LOCKED"
    assert postgres.epoch_seconds("x") == "EXTRACT(EPOCH FROM x)"
    assert postgres.ilike("f.name", ":p") == "f.name ILIKE :p"
    assert postgres.cast(":v", "uuid") == "CAST(:v AS uuid)"
    assert postgres.greatest("a", "b") == "GREATEST(a, b)"
    assert postgres.advisory_xact_lock() == "SELECT pg_advisory_xact_lock(hashtext(:key))"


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
            now=sqlite.sql_now(),
        ),
        {"ids": sqlite.any_param(["a"])},
    )
    rows = conn.execute("SELECT id, status, ts FROM t ORDER BY id").fetchall()
    assert rows[0][1] == "claimed"
    assert rows[1][1] == "done"
    assert rows[0][2] is not None

    conn.execute(
        "UPDATE t SET ts = {later} WHERE id = :id".format(
            later=sqlite.interval_after(sqlite.sql_now(), ":secs"),
        ),
        {"secs": 60, "id": "a"},
    )
    lease, now = conn.execute(
        "SELECT (SELECT ts FROM t WHERE id='a'), {now}".format(now=sqlite.sql_now())
    ).fetchone()
    assert lease > now


def test_sqlite_any_list_matches_only_listed_values():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE t (id TEXT)")
    conn.executemany("INSERT INTO t VALUES (?)", [("a",), ("b",), ("c",)])

    sql = "SELECT id FROM t WHERE {cond} ORDER BY id".format(
        cond=sqlite.any_list("id", ":ids")
    )
    rows = conn.execute(sql, {"ids": sqlite.any_param(["a", "c"])}).fetchall()
    assert [r[0] for r in rows] == ["a", "c"]


def test_sqlite_any_param_accepts_dashed_uuid_strings():
    """带横线的 UUID 字符串也要认：外面传进来的就是那种形态。"""
    value = "0d225318-9f11-425b-bb79-7f88b7d67b26"
    assert json.loads(sqlite.any_param([value])) == [
        "0d2253189f11425bbb797f88b7d67b26"
    ]
    assert sqlite.uuid_param(value) == "0d2253189f11425bbb797f88b7d67b26"


def test_any_param_shape_per_dialect():
    assert postgres.any_param(["a", "b"]) == ["a", "b"]
    assert json.loads(sqlite.any_param(["a", "b"])) == ["a", "b"]


def test_cast_kind_mapping():
    assert sqlite.cast(":v", "int") == "CAST(:v AS INTEGER)"
    assert sqlite.cast(":v", "uuid") == "CAST(:v AS TEXT)"
    assert postgres.cast(":v", "int") == "CAST(:v AS int)"
    with pytest.raises(KeyError):
        postgres.cast(":v", "nope")


def test_both_modules_expose_the_same_names():
    """两份实现必须同名：漏一个，切到另一边就是 AttributeError。"""
    from storage.dialect import postgres as pg
    from storage.dialect import sqlite as sq

    names = lambda m: {
        n
        for n, v in vars(m).items()
        if not n.startswith("_")
        and callable(v)
        and getattr(v, "__module__", None) == m.__name__
    }
    assert names(pg) == names(sq)
