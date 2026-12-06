
from __future__ import annotations

import json

from modules.quiz.judge import JudgeVerdict, judge_verdict_to_result, parse_verdict, render_judge_prompt


def _verdict(verdict: str, *, covered=(), missing=(), reason="说明", user_value=None, reference_value=None):
    return JudgeVerdict(
        verdict=verdict,
        covered=list(covered),
        missing=list(missing),
        reason=reason,
        user_value=user_value,
        reference_value=reference_value,
    )


def _prompt() -> str:
    return render_judge_prompt(
        question="该作业的平均周转时间是多少？",
        reference_answer="12.5",
        user_answer="十二点五",
        quiz_type="fill_blank",
    )




def test_prompt_writes_the_reason_differently_for_each_verdict():
    prompt = _prompt()

    assert "评价式" in prompt, "判对 / partial 要评价式（不念答案）"
    assert "答案式" in prompt, "判错才给正确结论"
    assert "不复述题干" in prompt
    assert "缺哪条要点" in prompt
    assert "先给正确结论" in prompt


def test_prompt_forbids_restating_the_reference_when_correct_or_partial():
    prompt = _prompt()

    assert "不给出参考答案" in prompt
    correct_line = next(line for line in prompt.splitlines() if "- correct" in line)
    partial_line = next(line for line in prompt.splitlines() if "- partial" in line)
    incorrect_line = next(line for line in prompt.splitlines() if "- incorrect" in line)
    assert "不给出参考答案" in correct_line
    assert "不给出参考答案" in partial_line
    assert "给正确结论" in incorrect_line




def test_numeric_line_is_appended_when_incorrect():
    is_correct, reason = judge_verdict_to_result(
        _verdict(
            "incorrect", missing=["12.5"], reason="13 与 12.5 不相等",
            user_value="13", reference_value="12.5",
        )
    )

    assert is_correct is False
    assert "数值核对" in reason
    assert "13" in reason and "12.5" in reason


def test_numeric_line_is_not_appended_when_correct():
    is_correct, reason = judge_verdict_to_result(
        _verdict(
            "correct", covered=["12.5"], reason="同一个值的另一种写法",
            user_value="十二点五", reference_value="12.5",
        )
    )

    assert is_correct is True
    assert "数值核对" not in reason
    assert "十二点五" not in reason
    assert "12.5" not in reason


def test_numeric_line_is_not_appended_when_partial():
    is_correct, reason = judge_verdict_to_result(
        _verdict(
            "partial", covered=["12.5"], missing=["单位"],
            reason="数值对，单位没写", user_value="十二点五", reference_value="12.5",
        )
    )

    assert is_correct is False
    assert "部分正确" in reason
    assert "数值核对" not in reason
    assert "12.5" not in reason


def test_numeric_values_survive_in_the_parsed_verdict():
    parsed = parse_verdict(
        json.dumps(
            {
                "verdict": "correct",
                "user_value": "十二点五",
                "reference_value": "12.5",
                "covered": ["12.5"],
                "missing": [],
                "reason": "同一个值",
            },
            ensure_ascii=False,
        )
    )

    assert parsed.user_value == "十二点五"
    assert parsed.reference_value == "12.5"
