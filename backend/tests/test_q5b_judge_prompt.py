"""判卷 prompt 与理由分叉（Q5b 施工单 §2）。

这一层是纯函数，不碰库不联网。钉两件事：

1. **`reason` 按 verdict 分三档写**（§2.2）：判对 / partial 是评价式（不念参考答案），
   判错才是答案式（给正确结论 + 说他错在哪）。prompt 里的 `reason` 是**用户唯一
   看得到**的那段文字（§2.1 只留一个字段），所以它的措辞就是产品口径。
2. **「数值核对」那一行只在 incorrect 时拼进 `judge_reason`**（§2.3）：判对 / partial
   时拼这句等于念出参考答案，与「判对不给答案」正面冲突；那两个数值照旧进
   `quiz_judge_done` 日志，排查不受影响。
"""

from __future__ import annotations

import json

from services.quiz_judge_service import (
    JudgeVerdict,
    judge_verdict_to_result,
    parse_verdict,
    render_judge_prompt,
)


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


# --------------------------------------------------------------------------
# §2.2 reason 按 verdict 分叉写
# --------------------------------------------------------------------------


def test_prompt_writes_the_reason_differently_for_each_verdict():
    """三档在 prompt 里各有各的写法，不能只写一句「说明判定理由」。"""
    prompt = _prompt()

    assert "评价式" in prompt, "判对 / partial 要评价式（不念答案）"
    assert "答案式" in prompt, "判错才给正确结论"
    # 三档各自的要点都在
    assert "不复述题干" in prompt
    assert "缺哪条要点" in prompt
    assert "先给正确结论" in prompt


def test_prompt_forbids_restating_the_reference_when_correct_or_partial():
    """判对 / partial 时不许把参考答案原文贴给学生——那是 §1.1 那张表的硬要求。"""
    prompt = _prompt()

    assert "不给出参考答案" in prompt
    # 这条约束要落在 correct 与 partial 两档上，不是只写一次就当覆盖了
    correct_line = next(line for line in prompt.splitlines() if "- correct" in line)
    partial_line = next(line for line in prompt.splitlines() if "- partial" in line)
    incorrect_line = next(line for line in prompt.splitlines() if "- incorrect" in line)
    assert "不给出参考答案" in correct_line
    assert "不给出参考答案" in partial_line
    # 判错反过来必须给答案（它是答案式说明），不能被上面那条约束带跑
    assert "给正确结论" in incorrect_line


# --------------------------------------------------------------------------
# §2.3 数值核对行只在 incorrect 时拼
# --------------------------------------------------------------------------


def test_numeric_line_is_appended_when_incorrect():
    """判错时两个数值必须留在理由里：那是「12.5 判成错」唯一的事后证据。"""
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
    """判对时那行等于把参考答案念一遍：不进理由（只进日志）。"""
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
    """partial 与判对同一口径：给了数值行，用户就能在其中读到参考答案。"""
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
    """数值旁证照旧解析出来：理由不再拼它，日志还要记它（§2.3「只进日志」）。"""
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
