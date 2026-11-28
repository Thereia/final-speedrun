"""迁移 030：`quizzes.quiz_type`（加列 → 按「有没有 options」回填 → 装 NOT NULL）。

钉两件在评审里反复争过的事：

1. **回填只认 `options`**。022 之前题型是模型自己挑的，022 给老套卡补的
   `DEFAULT ["single_choice","fill_blank"]` 意思是「两种都允许」，不是「按 slot 轮转」。
   所以「优先用 `slot % len(quiz_types)` 回填更准」是错的：一条 `options` 有值、
   `slot=1` 的老行会被写成 `fill_blank`（1 % 2 = 1），把选择题标成填空。
2. **幂等**：连跑两次第二次 0 行回填、装约束 no-op；跑完每一行都有 `quiz_type`。

这两条在共享库上验：先用 `DROP NOT NULL` 造出 030 之前形状的行（列在、值为 NULL），
再跑 `apply()`。收尾把造的行删掉——`apply()` 自己会把 NOT NULL 装回去。
"""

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
from services.notebook_service import NotebookService
from services.quiz_set_service import QuizSetService

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not db_available(), reason="需要真实 PostgreSQL（JSONB 与 NOT NULL 要看真约束）"
    ),
]


def _load_migration():
    """按文件路径加载迁移模块（migrations/ 不是包，文件名以数字开头，不能 import）。"""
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
    """造一本笔记本 + 一张「两种题型都允许」的套卡（022 的默认形状）。"""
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
    """插一行题（显式给 `quiz_type`，因为列已经 NOT NULL）。

    `options` 传 SQL 片段（`'["A","B"]'::jsonb` 或 `NULL`），与库里真正的形状一致。
    """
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
    """把列的可空性推到指定状态（造 030 之前的形状 / 收尾还原）。"""
    async with db() as session:
        action = "DROP NOT NULL" if nullable else "SET NOT NULL"
        await session.execute(text(f"ALTER TABLE quizzes ALTER COLUMN quiz_type {action}"))
        await session.commit()


async def _quiz_type(db, quiz_id: str) -> str | None:
    return await fetch_scalar(
        db, "SELECT quiz_type FROM quizzes WHERE id = :id", {"id": uuid.UUID(quiz_id)}
    )


async def _insert_without_type(db, set_id: str, slot: int, question: str) -> None:
    """插一行**不写** `quiz_type` 的题：NOT NULL 生效时它就该被库拒掉。"""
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
        # 装回 NOT NULL：不写这一列的插入被库拒掉（不是被应用层拦住）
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
        # 「回填只写迁移年代的两个词」**只在本用例造的那一行上验**：全表 GROUP BY 会
        # 把别的用例（以及跑挂的用例留下的残行）一起数进来，那些行本来就可能是
        # `short_answer`（迁移 030 之后才有的题型）。要断的是「回填写了什么」，
        # 不是「库里还有没有别的题型」。
        rows = await fetch_all(
            db, "SELECT quiz_type FROM quizzes WHERE id = :id", {"id": uuid.UUID(quiz_id)}
        )
        assert {row["quiz_type"] for row in rows} <= {"single_choice", "fill_blank"}
    finally:
        await _set_nullable(db, False)
        await cleanup_user(db, user)
