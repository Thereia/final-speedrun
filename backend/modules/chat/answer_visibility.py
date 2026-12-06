
from __future__ import annotations

from modules.quiz.judge import VERDICT_INCORRECT

SINGLE_CHOICE = "single_choice"


def reveals_answer(quiz_type: str | None, judge_verdict: str | None) -> bool:
    if quiz_type == SINGLE_CHOICE:
        return True
    return judge_verdict == VERDICT_INCORRECT


def reveals_explanation(quiz_type: str | None, *, answered: bool) -> bool:
    return answered and quiz_type == SINGLE_CHOICE
