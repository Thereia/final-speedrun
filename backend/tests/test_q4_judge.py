"""Q4 判卷的纯函数那一半：prompt、三档落库、坏返回怎么处理。

真库与提交链路在 `test_q4_short_answer_db.py`。这里不碰库、不联网：

- 判卷 prompt 必须把题目、要点式参考答案、学生答案都写进去，并把「空话判错」
  写成规则（验收 #9 钉的就是这条）。
- 三档怎么落到 `is_correct`（验收 #6–#8 的判定口径）：`correct` → true，
  `partial` / `incorrect` → false，`partial` 的理由里要写「命中 X/Y 条要点，缺：…」。
- 坏 JSON 重试一次、上游异常不重试、verdict 不在三档里也算坏返回（验收 #10/#11）。
"""

from __future__ import annotations

import json

import pytest

from services.quiz_judge_service import (
    JudgeUnavailable,
    JudgeVerdict,
    judge_answer,
    judge_verdict_to_result,
    render_judge_prompt,
)

_REFERENCE = "1. 公共左因子\n2. FIRST 集有交集\n3. 需要提取左因子"


def test_judge_prompt_carries_question_reference_and_answer():
    prompt = render_judge_prompt(
        question="LL(1) 为什么要求消除左递归？",
        reference_answer=_REFERENCE,
        user_answer="因为 FIRST 集会有交集",
        quiz_type="short_answer",
    )
    assert "LL(1) 为什么要求消除左递归？" in prompt
    assert _REFERENCE in prompt
    assert "因为 FIRST 集会有交集" in prompt
    # 空话判错是 prompt 里明写的规则（验收 #9 钉的行为）
    assert "对的" in prompt and "incorrect" in prompt


def test_correct_verdict_is_true():
    verdict = JudgeVerdict(
        verdict="correct", covered=["公共左因子"], missing=[], reason="要点都覆盖了"
    )
    is_correct, reason = judge_verdict_to_result(verdict)
    assert is_correct is True
    assert "要点都覆盖了" in reason


def test_partial_verdict_stays_wrong_and_names_the_missing_points():
    """`partial` → `is_correct=False`，但理由里要写「命中 X/Y 条要点，缺：…」。"""
    verdict = JudgeVerdict(
        verdict="partial",
        covered=["公共左因子"],
        missing=["FIRST 集有交集", "需要提取左因子"],
        reason="只答对一半",
    )
    is_correct, reason = judge_verdict_to_result(verdict)
    assert is_correct is False
    assert "部分正确" in reason
    assert "1/3" in reason
    assert "FIRST 集有交集" in reason
    # 模型自己的那句话仍然要给学生看
    assert "只答对一半" in reason


def test_incorrect_verdict_is_false():
    verdict = JudgeVerdict(
        verdict="incorrect", covered=[], missing=["公共左因子"], reason="没有实质内容"
    )
    is_correct, reason = judge_verdict_to_result(verdict)
    assert is_correct is False
    assert reason == "没有实质内容"


class _StubChat:
    """判卷用的模型替身：按脚本逐次返回正文，并记录被调了几次。"""

    def __init__(self, replies: list) -> None:
        self.replies = list(replies)
        self.calls = 0

    def text_with_finish_reason(
        self, messages, *, session_id=None, temperature=None, max_tokens=None,
        deadline_at=None, stage=None
    ):
        self.calls += 1
        reply = self.replies[min(self.calls - 1, len(self.replies) - 1)]
        if isinstance(reply, BaseException):
            raise reply
        return reply, "stop"


@pytest.mark.asyncio
async def test_bad_json_is_retried_once(monkeypatch):
    """第一次返回非 JSON、第二次正常 → 判出结论，模型被调 2 次（验收 #11）。"""
    from services import quiz_judge_service as module

    stub = _StubChat(
        [
            "我觉得答得还行。",  # 不是 JSON
            json.dumps(
                {"verdict": "correct", "covered": ["要点一"], "missing": [], "reason": "OK"},
                ensure_ascii=False,
            ),
        ]
    )
    monkeypatch.setattr(module, "get_chat_client", lambda: stub)

    verdict = await judge_answer(
        question="题干",
        reference_answer=_REFERENCE,
        user_answer="答案",
        quiz_type="short_answer",
    )
    assert verdict.verdict == "correct"
    assert stub.calls == 2


@pytest.mark.asyncio
async def test_bad_json_twice_is_a_failure(monkeypatch):
    """两次都不是 JSON → 判卷失败（调用方落 `failed`，验收 #10）。"""
    from services import quiz_judge_service as module

    stub = _StubChat(["不是 JSON", "还不是 JSON"])
    monkeypatch.setattr(module, "get_chat_client", lambda: stub)

    with pytest.raises(JudgeUnavailable):
        await judge_answer(
            question="题干",
            reference_answer=_REFERENCE,
            user_answer="答案",
            quiz_type="short_answer",
        )
    assert stub.calls == 2


@pytest.mark.asyncio
async def test_upstream_error_is_a_failure(monkeypatch):
    """上游抛异常（429 / 超时 / 5xx 都收敛成这一个出口）→ 判卷失败，不重试。"""
    from exceptions import UpstreamError
    from services import quiz_judge_service as module

    stub = _StubChat([UpstreamError("上游限流")])
    monkeypatch.setattr(module, "get_chat_client", lambda: stub)

    with pytest.raises(JudgeUnavailable):
        await judge_answer(
            question="题干",
            reference_answer=_REFERENCE,
            user_answer="答案",
            quiz_type="short_answer",
        )
    # 上游自己的重试在 llm.policy 里；这里没有「再调一次」的理由
    assert stub.calls == 1


@pytest.mark.asyncio
async def test_unknown_verdict_is_a_failure(monkeypatch):
    """JSON 合法但 verdict 不在三档里 → 也算坏返回（不能当成 incorrect 混过去）。"""
    from services import quiz_judge_service as module

    stub = _StubChat([json.dumps({"verdict": "maybe", "reason": "说不清"})])
    monkeypatch.setattr(module, "get_chat_client", lambda: stub)

    with pytest.raises(JudgeUnavailable):
        await judge_answer(
            question="题干",
            reference_answer=_REFERENCE,
            user_answer="答案",
            quiz_type="short_answer",
        )


