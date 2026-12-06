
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
        first = await migration_016.apply(session_factory=db)
        second = await migration_016.apply(session_factory=db)

        assert first.executed and second.executed

        assert second.created == []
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

        for table in ("material_quiz", "past_exam_quiz"):
            missing = await fetch_scalar(
                db,
                f"""
                SELECT COUNT(*) FROM {table} t
                WHERE NOT EXISTS (SELECT 1 FROM quizzes q WHERE q.id = t.id)
                """,
            )
            assert missing == 0, f"{table} 有行没搬过去"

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
