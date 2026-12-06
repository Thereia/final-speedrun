
from __future__ import annotations

import uuid

import pytest

from notebook_test_utils import (
    cleanup_user,
    db_available,
    fetch_all,
    unique_user,
)
from modules.notebook.service import NotebookService
from modules.quiz.set_service import QuizSetService
from modules.quiz.submission import QuizSubmissionService

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not db_available(), reason="需要真实 PostgreSQL（NOT NULL 与默认值要看真约束）"
    ),
]


async def _seed(db) -> tuple[str, str, str]:
    user = unique_user("t_q0")
    notebook_id = (
        await NotebookService(session_factory=db).create(user_id=user, title="判卷口径")
    )["notebook_id"]
    set_id = (
        await QuizSetService(session_factory=db).create(
            notebook_id=notebook_id, user_id=user, requested_count=3
        )
    )["id"]
    return user, notebook_id, set_id


async def _add_quiz(db, set_id: str, question: str, slot: int, answer: str = "答案") -> str:
    from sqlalchemy import text

    quiz_id = uuid.uuid4()
    async with db() as session:
        await session.execute(
            text(
                """
                INSERT INTO quizzes (id, set_id, slot, question, correct_answer, difficulty, quiz_type)
                VALUES (:id, :set_id, :slot, :q, :a, 'medium', 'fill_blank')
                """
            ),
            {
                "id": quiz_id,
                "set_id": uuid.UUID(set_id),
                "slot": slot,
                "q": question,
                "a": answer,
            },
        )
        await session.commit()
    return str(quiz_id)


async def _answer(
    db,
    quiz_id: str,
    set_id: str,
    notebook_id: str,
    user: str,
    attempt: int,
    *,
    is_correct: bool | None,
    judge_status: str | None = None,
    correct_answer: str | None = "答案",
) -> None:
    from sqlalchemy import text

    columns = (
        "(id, quiz_id, set_id, user_id, notebook_id, user_answer,"
        " correct_answer, is_correct, time_spent_seconds, attempt_number)"
    )
    values = (
        "(:id, :quiz_id, :set_id, :uid, :nb, '我的答案',"
        " :ans, :ok, 1, :attempt)"
    )
    params = {
        "id": uuid.uuid4(),
        "quiz_id": uuid.UUID(quiz_id),
        "set_id": uuid.UUID(set_id),
        "uid": user,
        "nb": uuid.UUID(notebook_id),
        "ans": correct_answer,
        "ok": is_correct,
        "attempt": attempt,
    }
    if judge_status is not None:
        columns = columns.replace("attempt_number)", "attempt_number, judge_status)")
        values = values.replace(":attempt)", ":attempt, :status)")
        params["status"] = judge_status

    async with db() as session:
        await session.execute(
            text(f"INSERT INTO user_quiz_history {columns} VALUES {values}"), params
        )
        await session.commit()


@pytest.mark.asyncio
async def test_unjudged_row_is_writable_and_old_shape_defaults_to_done(db):
    """异步判卷的第一块地基：对错未知也能落一行；不写状态的老形状仍是 done。"""
    user, notebook_id, set_id = await _seed(db)
    quiz_id = await _add_quiz(db, set_id, "SELECT 的作用是什么？", slot=0)
    try:
        await _answer(
            db, quiz_id, set_id, notebook_id, user, 1,
            is_correct=None, judge_status="pending", correct_answer=None,
        )
        await _answer(db, quiz_id, set_id, notebook_id, user, 2, is_correct=True)

        rows = await fetch_all(
            db,
            "SELECT attempt_number, is_correct, correct_answer, judge_status"
            " FROM user_quiz_history WHERE user_id = :uid ORDER BY attempt_number",
            {"uid": user},
        )
        assert [r["judge_status"] for r in rows] == ["pending", "done"]
        assert rows[0]["is_correct"] is None and rows[0]["correct_answer"] is None
        assert rows[1]["is_correct"] is True
    finally:
        await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_set_stats_count_only_judged_answers(db):
    """套卡统计：pending / failed 不进 attempted 与 correct，也不把已判结果顶掉。

    Q5c 之后「未判」拆成两格（`judging` / `unjudged`，见施工单 §1.4）:刚提交的 pending
    是「正在判」，算 `judging`；failed 是「没判出来」，算 `unjudged`。合成一个数的话，
    每次提交都会把正常在飞的那几秒闪成一次未判警报。
    """
    user, notebook_id, set_id = await _seed(db)
    answered = await _add_quiz(db, set_id, "已判的题", slot=0)
    waiting = await _add_quiz(db, set_id, "等判卷的题", slot=1)
    mixed = await _add_quiz(db, set_id, "判过一次又来一次的题", slot=2)
    try:
        await _answer(db, answered, set_id, notebook_id, user, 1, is_correct=True)
        await _answer(
            db, waiting, set_id, notebook_id, user, 1,
            is_correct=None, judge_status="pending",
        )
        await _answer(db, mixed, set_id, notebook_id, user, 1, is_correct=False)
        await _answer(
            db, mixed, set_id, notebook_id, user, 2,
            is_correct=None, judge_status="pending",
        )
        await _answer(
            db, mixed, set_id, notebook_id, user, 3,
            is_correct=None, judge_status="failed",
        )

        detail = await QuizSetService(session_factory=db).detail(set_id, user)
        by_question = {q["question"]: q for q in detail["quizzes"]}

        assert detail["stats"] == {
            "total": 3,
            "attempted": 2,
            "correct": 1,
            "accuracy": 0.5,
            "judging": 1,
            "unjudged": 1,
        }
        pending_attempt = by_question["等判卷的题"]["latest_attempt"]
        assert pending_attempt is not None
        assert pending_attempt["judge_status"] == "pending"
        assert pending_attempt["stale"] is False
        latest = by_question["判过一次又来一次的题"]["latest_attempt"]
        assert latest["judge_status"] == "failed"
        assert latest["stale"] is True
    finally:
        await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_global_history_ignores_unjudged_rows(db):
    """全局历史：未判的行不进分子、不进分母，也不进列表与分页 total。"""
    user, notebook_id, set_id = await _seed(db)
    right = await _add_quiz(db, set_id, "答对的题", slot=0)
    wrong = await _add_quiz(db, set_id, "答错的题", slot=1)
    waiting = await _add_quiz(db, set_id, "未判的题", slot=2)
    try:
        await _answer(db, right, set_id, notebook_id, user, 1, is_correct=True)
        await _answer(db, wrong, set_id, notebook_id, user, 1, is_correct=False)
        await _answer(
            db, waiting, set_id, notebook_id, user, 1,
            is_correct=None, judge_status="pending",
        )
        await _answer(
            db, wrong, set_id, notebook_id, user, 2,
            is_correct=None, judge_status="failed",
        )

        service = QuizSubmissionService(session_factory=db)
        history = await service.get_user_quiz_history(user, limit=100)

        assert history["summary"]["unique_quizzes"] == 2
        assert history["summary"]["total_correct"] == 1
        assert history["summary"]["total_attempts"] == 2
        assert history["summary"]["overall_accuracy"] == 0.5
        assert history["pagination"]["total"] == 2
        assert len(history["history"]) == 2
        assert "未判的题" not in [item["question"] for item in history["history"]]
    finally:
        await cleanup_user(db, user)
