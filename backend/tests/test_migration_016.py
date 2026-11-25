"""迁移 016 的回填：归档集归属、计数、历史回填（真实 PostgreSQL）。

016 是纯加法且可重复执行，所以这里直接对真库跑两遍 `apply()`：
第一遍建结构并搬家，第二遍必须一行不新增（幂等）。

钉住一条实测踩过的坑：搬题时 SELECT 必须按 (笔记本, 来源表) 过滤。少了这个过滤，
每本归档集都会复制整张旧表，结果所有题挤进第一本集（现场症状：
`requested_count=5` 的集里塞着 14 道题）。这里用「每本归档集里的题必须与它的
notebook_id / source 对得上」来钉死它。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from notebook_test_utils import (
    db_available,
    fetch_all,
    fetch_scalar,
    make_db,
    requires_db,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not db_available(), reason="需要真实 PostgreSQL（回填就是 SQL）"
    ),
]


def _load_migration():
    """按文件路径加载迁移模块（migrations/ 不是包，不能直接 import）。"""
    backend_root = Path(__file__).resolve().parents[1]
    name = "migration_016_quiz_sets"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, backend_root / "migrations" / "016_quiz_sets.py"
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


@requires_db
@pytest.mark.asyncio
async def test_backfill_is_idempotent_and_keeps_archive_sets_consistent():
    migration_016 = _load_migration()

    async with make_db() as db:
        # 显式传 session 工厂：apply 的默认参数在函数定义时就绑定了全局引擎，
        # 那个池可能属于另一个事件循环（跨用例复用时 "Event loop is closed"）
        first = await migration_016.apply(session_factory=db)
        second = await migration_016.apply(session_factory=db)

        assert first.executed and second.executed

        # 第二次跑不建新表（结构已存在）
        assert second.created == []
        # 结构约束在两次之后仍在（DROP IF EXISTS + ADD 的组合）
        assert await fetch_scalar(
            db,
            """
            SELECT COUNT(*) FROM pg_constraint
            WHERE conname IN ('user_quiz_history_has_quiz')
              AND conrelid = 'user_quiz_history'::regclass
            """,
        ) == 1
        assert await fetch_scalar(
            db,
            """
            SELECT COUNT(*) FROM pg_indexes
            WHERE indexname = 'uq_user_quiz_history_quiz_attempt'
            """,
        ) == 1

        # 每本归档集的题必须来自它自己的笔记本与来源表
        mismatched = await fetch_scalar(
            db,
            """
            SELECT COUNT(*)
            FROM quizzes q
            JOIN quiz_sets s ON s.id = q.set_id
            LEFT JOIN material_quiz m ON m.id = q.id
            LEFT JOIN past_exam_quiz p ON p.id = q.id
            WHERE s.title = '迁移归档 · 旧题目'
              AND (
                (s.source = 'material'
                 AND (m.id IS NULL OR m.notebook_id <> s.notebook_id))
                OR
                (s.source = 'past_exam'
                 AND (p.id IS NULL OR p.notebook_id <> s.notebook_id))
              )
            """,
        )
        assert mismatched == 0, "归档题落进了别人的套卡（搬题时漏了 WHERE）"

        # 计数与实际题数一致
        inconsistent = await fetch_all(
            db,
            """
            SELECT s.id, s.requested_count, s.generated_count,
                   (SELECT COUNT(*) FROM quizzes q WHERE q.set_id = s.id) AS actual
            FROM quiz_sets s
            WHERE s.title = '迁移归档 · 旧题目'
            """,
        )
        for row in inconsistent:
            assert row["requested_count"] == row["actual"]
            assert row["generated_count"] == row["actual"]

        # 搬家不丢题：旧表每一行都有对应的 quizzes 行
        for table in ("material_quiz", "past_exam_quiz"):
            missing = await fetch_scalar(
                db,
                f"""
                SELECT COUNT(*) FROM {table} t
                WHERE NOT EXISTS (SELECT 1 FROM quizzes q WHERE q.id = t.id)
                """,
            )
            assert missing == 0, f"{table} 有行没搬过去"

        # 做题历史全部挂上 quiz_id / set_id，且 set_id 与题所属的套卡一致
        assert await fetch_scalar(
            db,
            "SELECT COUNT(*) FROM user_quiz_history WHERE quiz_id IS NULL",
        ) == 0
        assert await fetch_scalar(
            db,
            """
            SELECT COUNT(*) FROM user_quiz_history h
            JOIN quizzes q ON q.id = h.quiz_id
            WHERE h.set_id IS DISTINCT FROM q.set_id
            """,
        ) == 0

        # 幂等：再跑一遍，归档集与题行数一个都不多
        archive_before = await fetch_scalar(
            db, "SELECT COUNT(*) FROM quiz_sets WHERE title = '迁移归档 · 旧题目'"
        )
        quizzes_before = await fetch_scalar(db, "SELECT COUNT(*) FROM quizzes")

        third = await migration_016.apply(session_factory=db)
        assert third.created == []

        assert await fetch_scalar(
            db, "SELECT COUNT(*) FROM quiz_sets WHERE title = '迁移归档 · 旧题目'"
        ) == archive_before
        assert await fetch_scalar(db, "SELECT COUNT(*) FROM quizzes") == quizzes_before
