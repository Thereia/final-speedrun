"""简答题判卷：要点覆盖式三档（`correct` / `partial` / `incorrect`）。

## 一次判卷长什么样

1. 把题目、**要点式参考答案**、学生答案拼成一段阅卷 prompt（`render_judge_prompt`）
2. 调一次模型（`judge_short_answer`），预算 10s；坏返回重试一次，预算两次共用
3. 三档落到 `is_correct`（`judge_verdict_to_result`）：只有 `correct` 是真；
   `partial` 的信息放进 `judge_reason`（「命中 2/3 条要点，缺：…」），不单开一列

## 这个模块**不碰数据库**

调模型的这段必须在事务外（施工单 §4.1b）：10s 全程占一条连接 + 一个事务，并发一
上来就吃光连接池。所以这里只做「给定三样文本，返回一个判定」；落库、状态机、重判的
claim 都在 `services/quiz_submission_service.py`。这条边界也是「以后改异步」的那一行
改动的落点。

## 失败只有一种出口

`JudgeUnavailable`。模型回了坏 JSON / 不是 JSON / verdict 不在三档里 → 重试一次后
抛它；上游异常（429 / 超时 / 5xx，已被 `llm.policy` 收敛成 `UpstreamError` /
`DeadlineExceeded`）→ 直接抛它，不再重试（重试在 policy 里已经做过三次）。
调用方接住它，把这一行落成 `judge_status='failed'`，提交仍然返回 200。
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass

import structlog

from config import get_chat_client

logger = structlog.get_logger()

# 一次判卷（含坏返回重试）的时间预算：施工单 §4.1b 给的 10s。
# 它是**同步提交**那条路径的等待上限，不是模型的默认超时——超了落 `failed`，
# 用户点重判，比让这个请求挂 60s 好。
JUDGE_BUDGET_S = 10.0

# 判卷的输出很短（一个 verdict + 两三个短语），800 够；给大了只是给网关更多时间
# 去超支那 10s。
_JUDGE_MAX_TOKENS = 800

# 判卷要可复现：同一份答案两次判出不同结论，用户会认为「这功能在瞎判」。
# 0 温度不能保证一致（模型本身不保证），但至少不主动加随机性。
_JUDGE_TEMPERATURE = 0.0

# 三档。`partial` 不单独存列：`is_correct` 保持 bool，统计口径不变，信息进理由。
VERDICTS = ("correct", "partial", "incorrect")

VERDICT_CORRECT = "correct"
VERDICT_PARTIAL = "partial"
VERDICT_INCORRECT = "incorrect"

_JUDGE_PROMPT_TEMPLATE = """你是阅卷老师。下面是一道简答题、它的参考答案要点，以及学生的答案。

【题目】
{question}

【参考答案要点】
{reference_answer}

【学生答案】
{user_answer}

判定规则：
1. 逐条核对参考答案的要点，学生答案必须**语义覆盖**才算命中；同义表述算命中，错别字不算错
2. 学生答了要点之外但正确的内容：不加分，也不扣分
3. 学生答了错误的内容：即使覆盖了部分要点，也判 incorrect
4. 只说"对的"/"同上"这类空话、没有实质内容 → incorrect
5. 不要因为篇幅短就判错；要点覆盖就行

【两个例子】
- 学生答案：「产生式右部两个候选中，FIRST 集有交集」→ correct（覆盖「公共左因子」要点）
- 学生答案：「不会」/「对的」/「上面说过了」→ incorrect（无实质内容）

只输出 JSON，不要解释：
{{"verdict":"correct|partial|incorrect",
 "covered":["命中的要点"],
 "missing":["没命中的要点"],
 "reason":"一句话说明判定理由（给学生看的）"}}
"""


class JudgeUnavailable(Exception):
    """判不出结论：模型回了坏 JSON（重试一次后仍坏）、上游异常、预算用完。

    调用方接住它 → `judge_status='failed'`、`is_correct` 留在 NULL、提交仍 200。
    它**不是** `AppException`：判卷失败是接受的失败面，不该让提交请求变成 503。
    """


@dataclass(frozen=True)
class JudgeVerdict:
    """一次判卷的结论。`covered` / `missing` 是给学生看的证据（凭它就能看出荒谬）。"""

    verdict: str
    covered: list[str]
    missing: list[str]
    reason: str


def render_judge_prompt(
    *,
    question: str,
    reference_answer: str,
    user_answer: str,
) -> str:
    """拼阅卷 prompt。纯函数：同样的三样文本永远得到同一段文字。"""
    return _JUDGE_PROMPT_TEMPLATE.format(
        question=(question or "").strip(),
        # 参考答案是要点式的多行文本：原样给，不要压缩成一行（模型逐条核对）
        reference_answer=(reference_answer or "").strip(),
        user_answer=(user_answer or "").strip(),
    )


def _string_list(value: object) -> list[str]:
    """要点列表：非列表 → 空；丢掉空串与非字符串项（不让一个坏元素毁掉整次判卷）。"""
    if not isinstance(value, list):
        return []
    return [
        item.strip()
        for item in value
        if isinstance(item, str) and item.strip()
    ]


def parse_verdict(content: str) -> JudgeVerdict:
    """模型正文 → `JudgeVerdict`；形状不对抛 `ValueError`（调用方据此重试）。

    JSON 可能被包在解释文字或 ```json 围栏里（与出题那条链同一个现实），所以先直接
    解析，失败再捞正文里的第一个对象。`verdict` 必须是三档之一：拿不准的词宁可算
    「判卷失败」，也不要当成 `incorrect` 混过去——那会把一次上游毛病记成学生答错。
    """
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
    )


def judge_verdict_to_result(verdict: JudgeVerdict) -> tuple[bool, str]:
    """三档 → `(is_correct, judge_reason)`。

    - `correct` → `(True, 理由)`
    - `partial` → `(False, "部分正确：命中 X/Y 条要点，缺：…")`：`is_correct` 保持
      bool（统计口径不变），「部分对」这件事只有理由说得清
    - `incorrect` → `(False, 理由)`

    理由是给学生看的，所以 `partial` 那条必须带上**缺了哪几条**：只写「部分正确」
    他不知道自己少答了什么。
    """
    reason = verdict.reason.strip()
    if verdict.verdict == VERDICT_CORRECT:
        return True, reason or "要点全部命中"
    if verdict.verdict == VERDICT_PARTIAL:
        hit = len(verdict.covered)
        total = hit + len(verdict.missing)
        missing = "、".join(verdict.missing) or "（模型没列出缺哪几条）"
        line = f"部分正确：命中 {hit}/{total} 条要点，缺：{missing}"
        return False, f"{line}。{reason}" if reason else line
    return False, reason or "答得不对：参考答案里的要点没有命中"


async def judge_short_answer(
    *,
    question: str,
    reference_answer: str,
    user_answer: str,
) -> JudgeVerdict:
    """调模型判一道简答题；判不出来抛 `JudgeUnavailable`。

    预算 `JUDGE_BUDGET_S` 由**两次尝试共用**（与出题链的 `_ask_json` 同一口径）：
    重试不是「再买一份 10s」，那样最坏情况会变成 20s。
    """
    prompt = render_judge_prompt(
        question=question,
        reference_answer=reference_answer,
        user_answer=user_answer,
    )
    deadline_at = time.monotonic() + JUDGE_BUDGET_S
    client = get_chat_client()

    last_error = "未知原因"
    for attempt in (1, 2):
        try:
            content, finish_reason = await asyncio.to_thread(
                client.text_with_finish_reason,
                [{"role": "user", "content": prompt}],
                session_id=None,  # 判卷是一问一答，不需要网关侧的会话复用
                temperature=_JUDGE_TEMPERATURE,
                max_tokens=_JUDGE_MAX_TOKENS,
                deadline_at=deadline_at,
                stage="quiz_judge",
            )
        except Exception as exc:  # noqa: BLE001 —— 429 / 超时 / 5xx 都算判不出来
            # 不在这里重试：`llm.policy` 已经按一次外部调用重试过三次，
            # 再包一层只会把 10s 的预算花在同一件注定失败的事上
            logger.warning(
                "quiz_judge_call_failed",
                attempt=attempt,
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
                finish_reason=finish_reason,
                content_len=len(content or ""),
                tail=(content or "")[-40:],
            )
            continue

        logger.info(
            "quiz_judge_done",
            attempt=attempt,
            verdict=verdict.verdict,
            covered=len(verdict.covered),
            missing=len(verdict.missing),
        )
        return verdict

    raise JudgeUnavailable(f"判卷返回不可用：{last_error}")
