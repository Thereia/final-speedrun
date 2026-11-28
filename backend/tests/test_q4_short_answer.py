"""Q4 简答题：不碰真库的那一半（题型放行、出题 prompt、落库题型的定型）。

真实库、真判卷链路在 `test_q4_short_answer_db.py`，判卷的纯函数在
`test_q4_judge.py`。这里全是纯函数与纯字符串：

1. **题型放行**（验收 #1）：`normalize_quiz_types` 认得 `short_answer`，不再 400；
   顺序仍按 `QUIZ_TYPES` 固定（顺序就是 `slot % len()` 的轮转顺序）。
2. **出题 prompt**（验收 #5 的一半）：简答分支要求「不给选项 + 要点式参考答案」，
   而且与填空那个分支**不是同一段文字**——两个分支一样就等于没加。
"""

from __future__ import annotations

import pytest

from services.quiz_generation_service import (
    _QUIZ_REQUIREMENTS,
    _render_quiz_prompt,
    _settled_quiz_type,
)
from services.quiz_set_service import normalize_quiz_types

# --------------------------------------------------------------------------
# 1. 题型放行（验收 #1）
# --------------------------------------------------------------------------


def test_short_answer_is_an_allowed_quiz_type():
    """`quiz_types=["single_choice","short_answer"]` 不再 400（验收 #1）。"""
    assert normalize_quiz_types(["single_choice", "short_answer"]) == [
        "single_choice",
        "short_answer",
    ]
    assert normalize_quiz_types(["short_answer"]) == ["short_answer"]


def test_quiz_types_keep_the_rotation_order():
    """顺序按 `QUIZ_TYPES` 固定，不按用户勾选顺序：轮转必须可复现。

    `allowed[slot % len(allowed)]` 是题型的唯一分配规则，用户先勾哪个不该改变
    「第 0 题是什么题型」。
    """
    assert normalize_quiz_types(["short_answer", "fill_blank", "single_choice"]) == [
        "single_choice",
        "fill_blank",
        "short_answer",
    ]
    # 空列表仍然是 400（一个都不勾就没有题型可出）
    with pytest.raises(Exception) as raised:
        normalize_quiz_types([])
    assert "至少选一种题型" in str(raised.value)


def test_default_types_stay_two():
    """省略 `quiz_types` 时默认仍是选择 + 填空：Q4 放行简答，但不塞进默认。

    默认多一种题型就是「我没勾简答，卡里却有简答」，而且每道都要多一次模型调用。
    """
    assert normalize_quiz_types(None) == ["single_choice", "fill_blank"]


def test_settled_quiz_type_follows_the_produced_shape():
    """落库的题型跟着**定型之后**的产物走，不跟着「请求里要的那一格」走。

    模型没按要求出题时（`_coerce_quiz_type` 降级），记成 wanted 会让界面拿选择题
    的题干渲染一个填空框。
    """
    # 模型按简答出题：没有选项 → 简答
    assert _settled_quiz_type({"options": None}, "short_answer") == "short_answer"
    # 模型给了一对选项：能当选择题做 → 选择题（哪怕这一格要的是简答）
    assert _settled_quiz_type({"options": ["A", "B"]}, "short_answer") == "single_choice"
    # 只有 1 个选项不算选择题（与 `_coerce_quiz_type` 同一判据）
    assert _settled_quiz_type({"options": ["A"]}, "fill_blank") == "fill_blank"
    assert _settled_quiz_type({"options": ["A"]}, "short_answer") == "short_answer"


# --------------------------------------------------------------------------
# 2. 出题 prompt 的简答分支（验收 #5 的一半）
# --------------------------------------------------------------------------


def test_short_answer_requirement_asks_for_bullet_points():
    """简答分支必须要求「不给选项 + 要点式参考答案」，否则判卷没有可比对象。"""
    requirement = _QUIZ_REQUIREMENTS["short_answer"]
    assert "要点" in requirement
    # options 必须是 null：简答没有选项可点
    assert "options 必须是 null" in requirement
    assert requirement != _QUIZ_REQUIREMENTS["fill_blank"]


def test_short_answer_example_keeps_escaped_newlines():
    """示例里的要点是 `\\n` 转义，不是真换行——否则模型照着把 JSON 拆行。"""
    from services.quiz_generation_service import _QUIZ_EXAMPLE_SHORT_ANSWER

    assert "\\n" in _QUIZ_EXAMPLE_SHORT_ANSWER


def test_short_answer_prompt_renders_its_own_requirement_block():
    """渲染出来的 prompt 里带的是简答那一段，不是选择/填空的。"""
    prompt = _render_quiz_prompt(topic=None, evidence=None, quiz_type="short_answer")
    assert _QUIZ_REQUIREMENTS["short_answer"] in prompt
    assert _QUIZ_REQUIREMENTS["fill_blank"] not in prompt
    assert _QUIZ_REQUIREMENTS["single_choice"] not in prompt
