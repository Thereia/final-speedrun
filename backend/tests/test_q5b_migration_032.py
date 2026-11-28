"""迁移 032：`user_quiz_history.judge_verdict` 加列 + 从 `is_correct` 回填老行。

钉三件事：

1. **加列幂等**：`ADD COLUMN IF NOT EXISTS`，连跑两次第二次 `column_added=False`，
   列可空（`NULL` = 这一行还没判出结论，不是「答错了」）。
2. **回填只认 `is_correct`**：`true → correct` / `false → incorrect`，
   `is_correct IS NULL` 的行（pending / failed）留 NULL。
3. **模型与库同形**：`models.py` 有这一列且可空，ORM 写入不写它时库里是 NULL。

用法（先备份，再执行）：
    cd backend
    .venv\\\\Scripts\\\\python.exe -m pytest tests/test_q5b_migration_032.py -v
"""

from __future__ import annotations

import importlib.util
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import text

from notebook_test_utils import (
    cleanup_user,
    db_available,
    fetch_all,
    fetch_scalar,
    unique_user,
)
from services.notebook_service import NotebookService
from services.quiz_set_service import QuizSetService

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not db_available(), reason="需要真实 PostgreSQL（加列、回填与可空都要看真 schema）"
    ),
]


def _load_migration():
    """按文件路径加载迁移模块（migrations/ 不是包，文件名以数字开头，不能 import）。"""
    backend_root = Path(__file__).resolve().parents[1]
    name = "migration_032_judge_verdict"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, backend_root / "migrations" / "032_judge_verdict.py"
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


async def _column_exists(db, table: str, column: str) -> bool:
    """列在不在：`fetch_scalar` 用的是 scalar_one()，查不到会抛，这里要的是「没有」。"""
    rows = await fetch_all(
        db,
        "SELECT 1 AS found FROM information_schema.columns"
        " WHERE table_name = :table AND column_name = :column",
        {"table": table, "column": column},
    )
    return len(rows) > 0


async def _is_nullable(db, table: str, column: str) -> bool:
    value = await fetch_scalar(
        db,
        "SELECT is_nullable FROM information_schema.columns"
        " WHERE table_name = :table AND column_name = :column",
        {"table": table, "column": column},
    )
    return value == "YES"


async def _drop_judge_verdict(db) -> None:
    """把列拿掉，好让 `apply()` 走一次「真的加列 + 真的回填」的分支。

    只跑已经迁移过的库，永远证明不了「加列那一条路径是通的」。这一列对老行全由回填
    重建，拿掉再建回来不丢语义（回填的输入 `is_correct` 一直在）。
    """
    async with db() as session:
        await session.execute(
            text("ALTER TABLE user_quiz_history DROP COLUMN IF EXISTS judge_verdict")
        )
        await session.commit()


async def _seed_user_with_rows(db) -> dict:
    """三个老行：判对 / 判错 / 没判出结论（`is_correct IS NULL`）。"""
    user = unique_user("t_m032")
    notebook_id = (
        await NotebookService(session_factory=db).create(user_id=user, title="迁移 032")
    )["notebook_id"]
    set_id = (
        await QuizSetService(session_factory=db).create(
            notebook_id=notebook_id, user_id=user, requested_count=1
        )
    )["id"]
    quiz_id = uuid.uuid4()
    async with db() as session:
        await session.execute(
            text(
                "INSERT INTO quizzes "
                "(id, set_id, slot, question, correct_answer, quiz_type,"
                " created_at, updated_at) "
                "VALUES (:id, :set_id, 0, '回填用题', '答', 'fill_blank', now(), now())"
            ),
            {"id": quiz_id, "set_id": uuid.UUID(set_id)},
        )
        for attempt, is_correct, status in ((1, True, "done"), (2, False, "done"), (3, None, "failed")):
            await session.execute(
                text(
                    "INSERT INTO user_quiz_history "
                    "(id, quiz_id, set_id, user_id, notebook_id, user_answer,"
                    " correct_answer, is_correct, judge_status, time_spent_seconds,"
                    " attempt_number, created_at) "
                    "VALUES (:id, :quiz_id, :set_id, :uid, :nb, '答', '答', :ok, :st,"
                    "        1, :attempt, now())"
                ),
                {
                    "id": uuid.uuid4(),
                    "quiz_id": quiz_id,
                    "set_id": uuid.UUID(set_id),
                    "uid": user,
                    "nb": uuid.UUID(notebook_id),
                    "ok": is_correct,
                    "st": status,
                    "attempt": attempt,
                },
            )
        await session.commit()
    return {"user": user, "notebook_id": notebook_id, "set_id": set_id, "quiz_id": str(quiz_id)}


@pytest.mark.asyncio
async def test_adds_the_column_and_backfills_then_runs_twice(db):
    """验收：连跑两次无报错；第一次加列 + 回填两行，第二次是 no-op。"""
    seed = await _seed_user_with_rows(db)
    try:
        if await _column_exists(db, "user_quiz_history", "judge_verdict"):
            # 已经迁移过的库：先拿掉，才能证明加列与回填这两条路径是通的
            await _drop_judge_verdict(db)

        first = await _load_migration().apply(db)
        second = await _load_migration().apply(db)

        assert first.executed is True
        assert first.column_added is True
        # 回填对**全库**可判的行生效（共享库里还有别的用户的作答）：至少那两行
        assert first.backfilled >= 2
        assert second.column_added is False
        assert second.backfilled == 0

        assert await _column_exists(db, "user_quiz_history", "judge_verdict") is True
        assert await _is_nullable(db, "user_quiz_history", "judge_verdict") is True

        rows = await fetch_all(
            db,
            "SELECT attempt_number, judge_verdict FROM user_quiz_history"
            " WHERE user_id = :uid ORDER BY attempt_number",
            {"uid": seed["user"]},
        )
        # `is_correct IS NULL` 的那行不许被猜成任何一档
        assert [row["judge_verdict"] for row in rows] == ["correct", "incorrect", None]

        # 全库口径：判出过对错的行都有 verdict，且与 is_correct 一致；没判的不许被回填
        assert (
            await fetch_scalar(
                db,
                "SELECT count(*) FROM user_quiz_history"
                " WHERE judge_verdict IS NULL AND is_correct IS NOT NULL",
            )
            == 0
        )
        assert (
            await fetch_scalar(
                db,
                "SELECT count(*) FROM user_quiz_history"
                " WHERE judge_verdict IS NULL AND judge_status IN ('pending', 'failed')"
                "   AND is_correct IS NULL"
            )
            >= 1
        )
    finally:
        # 无论如何把列留成「已迁移」的样子：后面所有用例都假设它在
        await _load_migration().apply(db)
        await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_models_declare_the_column_and_orm_write_leaves_it_null(db):
    """`models.py` 与库同形：有这一列、可空、不写它时库里是 NULL。"""
    from storage.models import UserQuizHistory

    assert hasattr(UserQuizHistory, "judge_verdict")
    assert UserQuizHistory.judge_verdict.nullable is True

    seed = await _seed_user_with_rows(db)
    try:
        async with db() as session:
            session.add(
                UserQuizHistory(
                    quiz_id=uuid.UUID(seed["quiz_id"]),
                    set_id=uuid.UUID(seed["set_id"]),
                    user_id=seed["user"],
                    notebook_id=uuid.UUID(seed["notebook_id"]),
                    user_answer="答",
                    correct_answer="答",
                    is_correct=True,
                    time_spent_seconds=1,
                    attempt_number=99,
                    created_at=datetime.now(timezone.utc),
                )
            )
            await session.commit()

        written = await fetch_scalar(
            db,
            "SELECT judge_verdict FROM user_quiz_history"
            " WHERE user_id = :uid AND attempt_number = 99",
            {"uid": seed["user"]},
        )
        assert written is None
    finally:
        await cleanup_user(db, seed["user"])
