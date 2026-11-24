"""PreferenceReviewer：一次 LLM 复盘把偏好 Markdown 更新掉。

接缝是 ``review(current_markdown, window_messages)``：输入是当前全文与一段
对话窗口，输出要么是新的整份 Markdown，要么 None（这一轮不写）。测试全用
假 LLM——不联网、不测模型质量，只测「什么算合法输出、什么必须拒」。

规则文案不逐字断言（措辞会改），只断言几条不能丢的口径还在 prompt 里：
显式长期偏好、原话出处、不得从话题/语气/工具推断、一次性请求不算、
已有内容逐字保留、一次最多新增 3 条、输出整份 Markdown、拿不准原样返回。
"""

import json

import pytest

from preferences.reviewer import PreferenceReviewer

pytestmark = pytest.mark.unit


class _FakeLLM:
    """记录 prompt，按配置返回 / 抛异常。"""

    def __init__(self, result=None, error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.calls: list[list] = []

    def json(self, messages, *, session_id=None):
        self.calls.append(messages)
        if self.error is not None:
            raise self.error
        return self.result

    def prompt_text(self, index: int = 0) -> str:
        return "\n".join(str(message.get("content", "")) for message in self.calls[index])


def _window() -> list[dict]:
    return [
        {"role": "user", "content": "以后都用中文回答，不要用英文"},
        {"role": "assistant", "content": "好的，以后都用中文。"},
    ]


def _review(result=None, error=None, current="", window=None):
    llm = _FakeLLM(result=result, error=error)
    reviewer = PreferenceReviewer(llm=llm)
    output = reviewer.review(current, _window() if window is None else window)
    return output, llm


# --------------------------------------------------------------------------
# prompt 必须带上的规则
# --------------------------------------------------------------------------


def test_prompt_carries_review_rules_and_conversation():
    _, llm = _review(result={"markdown": "- 用中文回答"})
    prompt = llm.prompt_text()

    assert "显式" in prompt
    assert "长期" in prompt
    assert "原话" in prompt
    assert "话题" in prompt and "推断" in prompt
    assert "一次性" in prompt
    assert "总是" in prompt and "记住" in prompt
    assert "逐字保留" in prompt
    assert "推翻" in prompt and "删除" in prompt
    assert "3 条" in prompt
    assert "整份 Markdown" in prompt
    assert "代码块" in prompt
    assert "拿不准" in prompt
    # 窗口里的原话必须真的进 prompt，否则模型没有复盘依据
    assert "以后都用中文回答" in prompt


# --------------------------------------------------------------------------
# 合法输出
# --------------------------------------------------------------------------


def test_valid_json_returns_new_markdown():
    result, _ = _review(
        result={"markdown": "- 用中文回答\n- 讲解先给结论"},
        current="- 用中文回答",
    )

    assert result == "- 用中文回答\n- 讲解先给结论"


def test_empty_lines_between_items_are_allowed():
    result, _ = _review(result={"markdown": "- 第一条\n\n- 第二条"})

    assert result == "- 第一条\n\n- 第二条"


def test_empty_markdown_is_allowed_when_there_was_nothing_before():
    result, _ = _review(result={"markdown": ""}, current="")

    assert result == ""


# --------------------------------------------------------------------------
# 拒收：非法形状 / 越界 / 误清空
# --------------------------------------------------------------------------


def test_malformed_json_is_none():
    result, _ = _review(error=json.JSONDecodeError("bad", "", 0))

    assert result is None


def test_missing_markdown_key_is_none():
    result, _ = _review(result={"other": "- 用中文回答"})

    assert result is None


def test_non_string_markdown_is_none():
    result, _ = _review(result={"markdown": 123})

    assert result is None


def test_markdown_over_4000_chars_is_rejected():
    result, _ = _review(result={"markdown": "- " + "很长的偏好" * 800})

    assert result is None


def test_non_list_markdown_is_rejected():
    result, _ = _review(result={"markdown": "# 偏好\n- 用中文回答"})

    assert result is None


def test_empty_result_cannot_wipe_existing_preferences():
    """旧内容非空时“返回空”按误清空处理：宁可不改，也不能把长期偏好清零。"""
    result, _ = _review(result={"markdown": ""}, current="- 用中文回答")

    assert result is None
    result, _ = _review(result={"markdown": "   \n"}, current="- 用中文回答")
    assert result is None


def test_llm_exception_is_none():
    result, _ = _review(error=TimeoutError("upstream timeout"))

    assert result is None
