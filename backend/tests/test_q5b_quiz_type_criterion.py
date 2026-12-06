
from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import text

from notebook_test_utils import (
    cleanup_user,
    db_available,
    fetch_all,
    fetch_scalar,
    unique_user,
)
from modules.quiz import generation as generation_module
from modules.notebook.service import NotebookService
from modules.quiz.generation import QuizGenerationService, _options_fit_answer
from modules.quiz.set_service import QuizSetService

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not db_available(), reason="需要真实 PostgreSQL（题目落库与槽位计数都在库里）"
    ),
]

_SUBSTRING_ANSWER = "原子的"
_SUBSTRING_OPTIONS = ["属性值必须是原子的", "允许重复", "必须非空"]




def test_substring_only_no_longer_qualifies():
    assert _options_fit_answer(_SUBSTRING_OPTIONS, _SUBSTRING_ANSWER) is False
    assert _options_fit_answer(["原子", "非空"], _SUBSTRING_ANSWER) is False


def test_normalized_equality_still_qualifies():
    assert _options_fit_answer(["原子的", "非空", "唯一"], _SUBSTRING_ANSWER) is True
    assert _options_fit_answer(["A. 10%", "B. 20%", "C. 30%"], "20%") is True


def test_empty_answer_never_fits():
    assert _options_fit_answer(["原子", "非空"], "") is False
    assert _options_fit_answer(["原子", "非空"], "   ") is False
    assert _options_fit_answer(None, "原子") is False




class _RecordingLogger:

    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def debug(self, event, **kwargs):
        self.events.append((event, kwargs))

    def info(self, event, **kwargs):
        self.events.append((event, kwargs))

    def warning(self, event, **kwargs):
        self.events.append((event, kwargs))

    def error(self, event, **kwargs):
        self.events.append((event, kwargs))

    def names(self) -> list[str]:
        return [event for event, _ in self.events]


class _StubModel:

    def __init__(self, options, answer, question="1NF 要求什么？") -> None:
        self.options = options
        self.answer = answer
        self.question = question
        self.calls = 0

    def text_with_finish_reason(
        self, messages, *, session_id=None, temperature=None, max_tokens=None,
        deadline_at=None, stage=None
    ):
        self.calls += 1
        question = f"{self.question}（第 {self.calls} 次）"
        return (
            json.dumps(
                {
                    "question": question,
                    "correct_answer": self.answer,
                    "options": self.options,
                    "explanation": "出题解析。",
                },
                ensure_ascii=False,
            ),
            "stop",
        )


async def _seed(db, *, count: int = 2) -> dict:
    user = unique_user("t_q5b_gen")
    notebook = await NotebookService(session_factory=db).create(user_id=user, title="生成判据")
    created = await QuizSetService(session_factory=db).create(
        notebook_id=notebook["notebook_id"],
        user_id=user,
        requested_count=count,
        quiz_types=["single_choice"],
    )
    claim = await QuizSetService(session_factory=db).claim(
        created["id"], owner="test:1:aaaaaaaa", lease_seconds=60, auto_retry_limit=1
    )
    assert claim is not None
    return {
        "user": user,
        "notebook_id": notebook["notebook_id"],
        "set_id": created["id"],
        "token": claim["lease_token"],
    }


async def _generate(db, monkeypatch, seed: dict, *, options, answer, slot: int = 0) -> dict:
    recorder = _RecordingLogger()
    monkeypatch.setattr(generation_module, "logger", recorder)
    stub = _StubModel(options, answer)
    monkeypatch.setattr(generation_module, "get_chat_client", lambda: stub)
    quiz = await QuizGenerationService(session_factory=db).generate_quiz_with_verification(
        set_id=seed["set_id"], slot=slot, lease_token=seed["token"], quiz_type="single_choice",
    )
    return {"quiz": quiz, "logger": recorder, "model": stub}


@pytest.mark.asyncio
async def test_mismatched_options_degrade_to_fill_blank_instead_of_being_dropped(
    db, monkeypatch
):
    """#20 / #21：互子串不再接受 → 降级成填空 + `quiz_options_mismatch`，题仍在。

    「仍在」是这条的重点：返回 None 会被 worker 当成「位置被占」，套卡就留一个
    没有解释、也不会被自动补上的洞。
    """
    seed = await _seed(db)
    try:
        result = await _generate(
            db, monkeypatch, seed, options=_SUBSTRING_OPTIONS, answer=_SUBSTRING_ANSWER
        )

        assert result["quiz"] is not None, "降级的题必须照常落库，不能返回 None"
        assert "quiz_options_mismatch" in result["logger"].names()

        rows = await fetch_all(
            db,
            "SELECT slot, quiz_type, options, correct_answer FROM quizzes"
            " WHERE set_id = :id",
            {"id": uuid.UUID(seed["set_id"])},
        )
        assert len(rows) == 1, "套卡题数不变：这道题仍然占着 slot 0"
        assert rows[0]["slot"] == 0
        assert rows[0]["quiz_type"] == "fill_blank"
        assert rows[0]["options"] is None
        assert rows[0]["correct_answer"] == _SUBSTRING_ANSWER

        failed = await fetch_scalar(
            db, "SELECT failed_count FROM quiz_sets WHERE id = :id",
            {"id": uuid.UUID(seed["set_id"])},
        )
        assert failed == 0
    finally:
        await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_an_option_equal_to_the_answer_stays_a_choice_question(db, monkeypatch):
    """判据收紧不能过头：有一条选项与答案归一化后相等，就仍然是一道选择题。"""
    seed = await _seed(db)
    try:
        result = await _generate(
            db, monkeypatch, seed, options=["A. 10%", "B. 20%", "C. 30%"], answer="20%"
        )

        assert result["quiz"] is not None
        assert "quiz_options_mismatch" not in result["logger"].names()
        rows = await fetch_all(
            db,
            "SELECT quiz_type, options FROM quizzes WHERE set_id = :id",
            {"id": uuid.UUID(seed["set_id"])},
        )
        assert rows[0]["quiz_type"] == "single_choice"
        assert rows[0]["options"] == ["A. 10%", "B. 20%", "C. 30%"]
    finally:
        await cleanup_user(db, seed["user"])
