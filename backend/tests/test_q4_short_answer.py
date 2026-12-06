
from __future__ import annotations

import pytest

from modules.quiz.generation import _QUIZ_REQUIREMENTS, _render_quiz_prompt, _settled_quiz_type
from modules.quiz.set_service import normalize_quiz_types



def test_short_answer_is_an_allowed_quiz_type():
    assert normalize_quiz_types(["single_choice", "short_answer"]) == [
        "single_choice",
        "short_answer",
    ]
    assert normalize_quiz_types(["short_answer"]) == ["short_answer"]


def test_quiz_types_keep_the_rotation_order():
    assert normalize_quiz_types(["short_answer", "fill_blank", "single_choice"]) == [
        "single_choice",
        "fill_blank",
        "short_answer",
    ]
    with pytest.raises(Exception) as raised:
        normalize_quiz_types([])
    assert "至少选一种题型" in str(raised.value)


def test_default_types_stay_two():
    assert normalize_quiz_types(None) == ["single_choice", "fill_blank"]


def test_settled_quiz_type_follows_the_produced_shape():
    assert _settled_quiz_type({"options": None}, "short_answer") == "short_answer"
    assert _settled_quiz_type({"options": ["A", "B"]}, "short_answer") == "single_choice"
    assert _settled_quiz_type({"options": ["A"]}, "fill_blank") == "fill_blank"
    assert _settled_quiz_type({"options": ["A"]}, "short_answer") == "short_answer"




def test_short_answer_requirement_asks_for_bullet_points():
    requirement = _QUIZ_REQUIREMENTS["short_answer"]
    assert "要点" in requirement
    assert "options 必须是 null" in requirement
    assert requirement != _QUIZ_REQUIREMENTS["fill_blank"]


def test_short_answer_example_keeps_escaped_newlines():
    from modules.quiz.generation import _QUIZ_EXAMPLE_SHORT_ANSWER

    assert "\\n" in _QUIZ_EXAMPLE_SHORT_ANSWER


def test_short_answer_prompt_renders_its_own_requirement_block():
    prompt = _render_quiz_prompt(topic=None, evidence=None, quiz_type="short_answer")
    assert _QUIZ_REQUIREMENTS["short_answer"] in prompt
    assert _QUIZ_REQUIREMENTS["fill_blank"] not in prompt
    assert _QUIZ_REQUIREMENTS["single_choice"] not in prompt
