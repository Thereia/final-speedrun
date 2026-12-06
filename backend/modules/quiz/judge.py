
from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass

import structlog

from config import get_chat_client

logger = structlog.get_logger()

JUDGE_BUDGET_S = 10.0

_JUDGE_MAX_TOKENS = 800

_JUDGE_TEMPERATURE = 0.0

VERDICTS = ("correct", "partial", "incorrect")

VERDICT_CORRECT = "correct"
VERDICT_PARTIAL = "partial"
VERDICT_INCORRECT = "incorrect"

_QUIZ_TYPE_LABEL = {
    "fill_blank": "填空题",
    "short_answer": "简答题",
}
_DEFAULT_QUIZ_TYPE_LABEL = "题目"

_JUDGE_PROMPT_TEMPLATE = """你是阅卷老师。下面是一道{quiz_type_label}、它的参考答案，以及学生的答案。

【题目】
{question}

【参考答案】
{reference_answer}

【学生答案】
{user_answer}

判定规则：
1. 参考答案「只做参考」，不是唯一正确的写法：学生答案与参考答案「方向一致」就算对，不要求逐条对齐；学生用了不同但正确的说法、举了别的例子、答得更简略，判 correct
2. 小细节错误只纠正不判错：用词、写法、单位写法、次要细节上的差异写进 reason 提醒即可，仍然判 correct；只有方向错、概念错、数值不对才算错
3. 答案通常很短（一个词、一个短语、一个数值），答到点子上就算对，不要因为篇幅短就判错
4. 数值必须严格相等：12.5、十二点五、25/2 是同一个值，都算对；12.5 与 13 不是同一个值，判 incorrect。唯一例外是参考答案为无限小数或位数很多时允许四舍五入：参考答案是 16.666666… 时答 16.7 算对；参考答案是 19.79486 时答 19.8 算对、答 19.7 算错
5. 学生答了参考之外但正确的内容：不加分，也不扣分
6. 只说「对的」「不会」「同上」「上面说过了」这类空话、没有实质内容 → incorrect
7. 三档怎么用：方向对、说到点子上 → correct；只覆盖了一部分实质要点 → partial；方向错、概念错、数值不对、空话 → incorrect

reason 怎么写（按 verdict 分三档，学生在界面上只看得到这段文字）：
- correct：评价式。肯定他答对了哪一点，一句即可；不复述题干，不给出参考答案原文
- partial：评价式。先说答对了什么，再具体说缺哪条要点（把 missing 里的要点写进去）；不给出参考答案原文
- incorrect：答案式。先给正确结论（把【参考答案】里的答案写出来），再说他错在哪

【几个例子】
- 学生答案：「产生式右部两个候选中，FIRST 集有交集」→ correct（覆盖「公共左因子」要点）
- 学生答案：「不会」/「对的」/「上面说过了」→ incorrect（无实质内容）
- 参考答案 12.5，学生答案「十二点五」→ correct（同一个值的另一种写法，user_value 填「十二点五」）
- 参考答案 12.5，学生答案「13」→ incorrect（数值必须严格相等，user_value 填「13」）

只输出 JSON，不要解释：
{{"verdict":"correct|partial|incorrect",
 "user_value":"学生答案里的那个数值，原样抄；这道题不涉及数值时给 null",
 "reference_value":"参考答案里的那个数值，原样抄；这道题不涉及数值时给 null",
 "covered":["命中的要点"],
 "missing":["没命中的要点"],
 "reason":"按上面三档的写法，给学生看的那段话"}}
"""

_NUMERIC_LINE_PREFIX = "数值核对"


class JudgeUnavailable(Exception):
    pass


@dataclass(frozen=True)
class JudgeVerdict:

    verdict: str
    covered: list[str]
    missing: list[str]
    reason: str
    user_value: str | None = None
    reference_value: str | None = None


def render_judge_prompt(
    *,
    question: str,
    reference_answer: str,
    user_answer: str,
    quiz_type: str,
) -> str:
    return _JUDGE_PROMPT_TEMPLATE.format(
        quiz_type_label=_QUIZ_TYPE_LABEL.get(quiz_type, _DEFAULT_QUIZ_TYPE_LABEL),
        question=(question or "").strip(),
        reference_answer=(reference_answer or "").strip(),
        user_answer=(user_answer or "").strip(),
    )


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [
        item.strip()
        for item in value
        if isinstance(item, str) and item.strip()
    ]


def _scalar_text(value: object) -> str | None:
    if isinstance(value, str):
        text = value.strip()
        return text or None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return None


def parse_verdict(content: str) -> JudgeVerdict:
    body = content or ""
    payload: object = None
    try:
        payload = json.loads(body)
    except (json.JSONDecodeError, TypeError):
        match = re.search(r"\{.*\}", body, re.DOTALL)
        if match:
            try:
                payload = json.loads(match.group())
            except json.JSONDecodeError:
                payload = None
    if not isinstance(payload, dict):
        raise ValueError(f"判卷返回不是 JSON 对象：{body[:100]}")

    verdict = payload.get("verdict")
    if not isinstance(verdict, str) or verdict.strip().lower() not in VERDICTS:
        raise ValueError(f"判卷返回的 verdict 不在三档里：{verdict!r}")
    reason = payload.get("reason")
    return JudgeVerdict(
        verdict=verdict.strip().lower(),
        covered=_string_list(payload.get("covered")),
        missing=_string_list(payload.get("missing")),
        reason=reason.strip() if isinstance(reason, str) else "",
        user_value=_scalar_text(payload.get("user_value")),
        reference_value=_scalar_text(payload.get("reference_value")),
    )


def _numeric_line(verdict: JudgeVerdict) -> str:
    user_value = (verdict.user_value or "").strip()
    reference_value = (verdict.reference_value or "").strip()
    if not user_value and not reference_value:
        return ""
    parts = []
    if user_value:
        parts.append(f"作答 {user_value}")
    if reference_value:
        parts.append(f"参考答案 {reference_value}")
    return f"{_NUMERIC_LINE_PREFIX}：" + " / ".join(parts)


def _join_sentences(head: str, tail: str | None) -> str:
    head = head.rstrip().rstrip("。.．").rstrip()
    if not tail:
        return head
    return f"{head}。{tail}" if head else tail


def judge_verdict_to_result(verdict: JudgeVerdict) -> tuple[bool, str]:
    reason = verdict.reason.strip()

    if verdict.verdict == VERDICT_CORRECT:
        return True, reason or "要点全部命中"
    if verdict.verdict == VERDICT_PARTIAL:
        hit = len(verdict.covered)
        total = hit + len(verdict.missing)
        missing = "、".join(verdict.missing) or "（模型没列出缺哪几条）"
        line = f"部分正确：命中 {hit}/{total} 条要点，缺：{missing}"
        return False, f"{line}。{reason}" if reason else line

    main = reason or "答得不对：参考答案里的要点没有命中"
    numeric = _numeric_line(verdict)
    return False, _join_sentences(main, numeric)


async def judge_answer(
    *,
    question: str,
    reference_answer: str,
    user_answer: str,
    quiz_type: str,
) -> JudgeVerdict:
    prompt = render_judge_prompt(
        question=question,
        reference_answer=reference_answer,
        user_answer=user_answer,
        quiz_type=quiz_type,
    )
    deadline_at = time.monotonic() + JUDGE_BUDGET_S
    client = get_chat_client()

    last_error = "未知原因"
    for attempt in (1, 2):
        try:
            content, finish_reason = await asyncio.to_thread(
                client.text_with_finish_reason,
                [{"role": "user", "content": prompt}],
                session_id=None,
                temperature=_JUDGE_TEMPERATURE,
                max_tokens=_JUDGE_MAX_TOKENS,
                deadline_at=deadline_at,
                stage="quiz_judge",
            )
        except Exception as exc:  # noqa: BLE001 —— 429 / 超时 / 5xx 都算判不出来
            logger.warning(
                "quiz_judge_call_failed",
                attempt=attempt,
                quiz_type=quiz_type,
                error=str(exc),
            )
            raise JudgeUnavailable(f"判卷调用失败：{exc}") from exc

        try:
            verdict = parse_verdict(content)
        except ValueError as exc:
            last_error = str(exc)
            logger.warning(
                "quiz_judge_bad_payload",
                attempt=attempt,
                quiz_type=quiz_type,
                finish_reason=finish_reason,
                content_len=len(content or ""),
                tail=(content or "")[-40:],
            )
            continue

        logger.info(
            "quiz_judge_done",
            attempt=attempt,
            quiz_type=quiz_type,
            verdict=verdict.verdict,
            covered=len(verdict.covered),
            missing=len(verdict.missing),
            user_value=verdict.user_value,
            reference_value=verdict.reference_value,
        )
        return verdict

    raise JudgeUnavailable(f"判卷返回不可用：{last_error}")
