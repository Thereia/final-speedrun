
from __future__ import annotations

import importlib.util
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from notebook_test_utils import (
    cleanup_user,
    db_available,
    fetch_all,
    fetch_scalar,
    unique_user,
)
from modules.notebook.service import NotebookService
from modules.quiz.set_service import QuizSetService

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not db_available(), reason="需要真实 PostgreSQL（JSONB 与 NOT NULL 要看真约束）"
    ),
]


def _load_migration():
    backend_root = Path(__file__).resolve().parents[1]
    name = "migration_030_quiz_type"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, backend_root / "migrations" / "030_quiz_type.py"
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


async def _seed(db) -> tuple[str, str]:
    user = unique_user("t_q4_m030")
    notebook_id = (
        await NotebookService(session_factory=db).create(user_id=user, title="迁移 030")
    )["notebook_id"]
    set_id = (
        await QuizSetService(session_factory=db).create(
            notebook_id=notebook_id,
            user_id=user,
            requested_count=2,
        )
    )["id"]
    return user, set_id


async def _add_quiz(db, set_id: str, *, slot: int, question: str, options: str | None) -> str:
    quiz_id = uuid.uuid4()
    async with db() as session:
        await session.execute(
            text(
                f"""
                INSERT INTO quizzes
                    (id, set_id, slot, question, correct_answer, options, quiz_type,
                     created_at, updated_at)
                VALUES (:id, :set_id, :slot, :q, '答案', {options}, 'fill_blank',
                        now(), now())
                """
            ),
            {
                "id": quiz_id,
                "set_id": uuid.UUID(set_id),
                "slot": slot,
                "q": question,
            },
        )
        await session.commit()
    return str(quiz_id)


async def _set_nullable(db, nullable: bool) -> None:
    async with db() as session:
        action = "DROP NOT NULL" if nullable else "SET NOT NULL"
        await session.execute(text(f"ALTER TABLE quizzes ALTER COLUMN quiz_type {action}"))
        await session.commit()


async def _quiz_type(db, quiz_id: str) -> str | None:
    return await fetch_scalar(
        db, "SELECT quiz_type FROM quizzes WHERE id = :id", {"id": uuid.UUID(quiz_id)}
    )


async def _insert_without_type(db, set_id: str, slot: int, question: str) -> None:
    async with db() as session:
        await session.execute(
            text(
                """
                INSERT INTO quizzes (id, set_id, slot, question, correct_answer, created_at, updated_at)
                VALUES (:id, :set_id, :slot, :q, '答案', now(), now())
                """
            ),
            {
                "id": uuid.uuid4(),
                "set_id": uuid.UUID(set_id),
                "slot": slot,
                "q": question,
            },
        )
        await session.commit()


@pytest.mark.asyncio
async def test_backfill_uses_options_not_slot_rotation(db):
    """验收 #4：`options` 有值、`slot=1` 的老行必须回填成 `single_choice`。

    按 `slot % len(quiz_types)` 回填会写成 `fill_blank`（1 % 2 = 1），这条就红。
    """
    user, set_id = await _seed(db)
    try:
        await _set_nullable(db, True)
        blank = await _add_quiz(db, set_id, slot=0, question="填空题老行", options="NULL")
        choice = await _add_quiz(
            db, set_id, slot=1, question="选择题老行", options="'[\"A) 甲\", \"B) 乙\"]'::jsonb"
        )
        async with db() as session:
            await session.execute(
                text("UPDATE quizzes SET quiz_type = NULL WHERE id = ANY(:ids)"),
                {"ids": [uuid.UUID(blank), uuid.UUID(choice)]},
            )
            await session.commit()

        report = await _load_migration().apply(db)

        assert report.backfilled == 2
        assert await _quiz_type(db, choice) == "single_choice"
        assert await _quiz_type(db, blank) == "fill_blank"
        with pytest.raises(IntegrityError):
            await _insert_without_type(db, set_id, slot=1, question="形状不对的题")
    finally:
        await _set_nullable(db, False)
        await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_migration_is_idempotent(db):
    """验收 #3：连跑两次不报错，第二次 0 行回填、装约束 no-op，老行全部有值。"""
    user, set_id = await _seed(db)
    try:
        await _set_nullable(db, True)
        quiz_id = await _add_quiz(db, set_id, slot=0, question="老行", options="NULL")
        async with db() as session:
            await session.execute(
                text("UPDATE quizzes SET quiz_type = NULL WHERE id = :id"),
                {"id": uuid.UUID(quiz_id)},
            )
            await session.commit()

        first = await _load_migration().apply(db)
        second = await _load_migration().apply(db)

        assert first.backfilled >= 1
        assert first.not_null_added is True
        assert second.backfilled == 0
        assert second.not_null_added is False
        assert second.column_added is False
        missing = await fetch_scalar(
            db, "SELECT count(*) FROM quizzes WHERE quiz_type IS NULL"
        )
        assert missing == 0
        rows = await fetch_all(
            db, "SELECT quiz_type FROM quizzes WHERE id = :id", {"id": uuid.UUID(quiz_id)}
        )
        assert {row["quiz_type"] for row in rows} <= {"single_choice", "fill_blank"}
    finally:
        await _set_nullable(db, False)
        await cleanup_user(db, user)
