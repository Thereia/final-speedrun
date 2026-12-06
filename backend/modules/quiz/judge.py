"""填空 / 简答判卷：要点覆盖式三档（`correct` / `partial` / `incorrect`）。

## 哪些题过模型

选择题不过：它有真正的标准答案，`normalize_answer` 文本比较就够，没有模糊地带，
也不该为一次字符串相等买一次模型调用。填空题与简答题都过模型——填空题的答案虽然
短，但「说得对」不等于「写得一模一样」（同义词、另一种数值写法都算对）。

## 一次判卷长什么样

1. 把题目、**参考答案**、学生答案按题型拼成一段阅卷 prompt（`render_judge_prompt`）
2. 调一次模型（`judge_answer`），预算 10s；坏返回重试一次，预算两次共用
3. 三档落到 `is_correct`（`judge_verdict_to_result`）：只有 `correct` 是真；
   `partial` 的信息放进 `judge_reason`（「命中 2/3 条要点，缺：…」），不单开一列

## 判卷标准写在 prompt 里，不写代码

参考要点只做参考、方向对即可、小细节错只纠正、短答案不判错、数值必须严格相等
（`12.5` == `十二点五` == `25/2`，但 `!= 13`；参考答案是无限小数时允许四舍五入），
这些**全部是 `_JUDGE_PROMPT_TEMPLATE` 里的文字**。代码里没有一行判数值：一旦写成
代码，就要为每种题型各写一套规则，而模型本来就能处理「意思对了但写法不同」。

排查用的旁证反过来要落库：模型给的 `user_value` / `reference_value` 进
`quiz_judge_done` 日志；判错时还会被 `judge_verdict_to_result` 拼进 `judge_reason`
（`数值核对：作答 13 / 参考答案 12.5`），这样「12.5 被判成错」这类事事后查得到。
判对 / partial 时**不拼**：那两档不给参考答案，一行「数值核对」等于把它念出来。

## 这个模块**不碰数据库**

调模型的这段必须在事务外（施工单 §4.1b）：10s 全程占一条连接 + 一个事务，并发一
上来就吃光连接池。所以这里只做「给定四样文本，返回一个判定」；落库、状态机、重判的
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

# 题型在 prompt 里的中文措辞。模型要知道自己在判哪一种：填空题的答案通常只有一个
# 词或一个数值，「短」是正常的；简答题才期待成段的话。
_QUIZ_TYPE_LABEL = {
    "fill_blank": "填空题",
    "short_answer": "简答题",
}
# 没见过的题型（不该发生）用中性词：说错题型比不说更糟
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

# 数值旁证在理由里的前缀：排查时按这个词 grep 得到「判的是哪两个数」。
_NUMERIC_LINE_PREFIX = "数值核对"


class JudgeUnavailable(Exception):
    """判不出结论：模型回了坏 JSON（重试一次后仍坏）、上游异常、预算用完。

    调用方接住它 → `judge_status='failed'`、`is_correct` 留在 NULL、提交仍 200。
    它**不是** `AppException`：判卷失败是接受的失败面，不该让提交请求变成 503。
    """


@dataclass(frozen=True)
class JudgeVerdict:
    """一次判卷的结论。`covered` / `missing` 是给学生看的证据（凭它就能看出荒谬）。

    `user_value` / `reference_value` 是**排查用的旁证**，只在这道题涉及数值时才有：
    学生写了 13、参考答案是 12.5 时，两句话都对不上就成了「模型为什么这么判」的唯一线索。
    它们不进 `is_correct`（判对判错只看 `verdict`），只是随理由落库。
    """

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
    """拼阅卷 prompt。纯函数：同样的四样入参永远得到同一段文字。

    `quiz_type` 只影响开头那句「下面是一道填空题 / 简答题」：同一套规则，两种题型
    的合理期待不同（填空答一个词是对的，简答答一个词往往不够）。
    """
    return _JUDGE_PROMPT_TEMPLATE.format(
        quiz_type_label=_QUIZ_TYPE_LABEL.get(quiz_type, _DEFAULT_QUIZ_TYPE_LABEL),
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


def _scalar_text(value: object) -> str | None:
    """数值旁证：字符串原样留（保留「十二点五」这种写法本身），数字转文本。

    它是可选的旁证，不是判定依据：模型给了个数、或给了 `null`/列表，都不该让整次
    判卷失败——那会把一次「判出来了但没填旁证」记成判卷失败，用户白点一次重判。
    """
    if isinstance(value, str):
        text = value.strip()
        return text or None
    # bool 是 int 的子类，`True` 不该变成 "True"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return None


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
        user_value=_scalar_text(payload.get("user_value")),
        reference_value=_scalar_text(payload.get("reference_value")),
    )


def _numeric_line(verdict: JudgeVerdict) -> str:
    """把两个数值旁证拼成一行；没有就不给这一行（不涉及数值的题不该多出噪音）。"""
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
    """把两句话接起来，中间只留一个句号。

    模型的 `reason` 常常自带句尾「。」（实测真模型就带），直接 `f"{head}。{tail}"`
    会得到「…不相等。。数值核对：…」。这里先剥掉 head 末尾的句号/句点。
    """
    head = head.rstrip().rstrip("。.．").rstrip()
    if not tail:
        return head
    return f"{head}。{tail}" if head else tail


def judge_verdict_to_result(verdict: JudgeVerdict) -> tuple[bool, str]:
    """三档 → `(is_correct, judge_reason)`。

    - `correct` → `(True, 理由)`
    - `partial` → `(False, "部分正确：命中 X/Y 条要点，缺：…")`：`is_correct` 保持
      bool（统计口径不变），「部分对」这件事只有理由说得清
    - `incorrect` → `(False, 理由)`

    理由是给学生看的，所以 `partial` 那条必须带上**缺了哪几条**：只写「部分正确」
    他不知道自己少答了什么。

    **「数值核对」那一行只在 `incorrect` 时拼**（施工单 §2.3）：判对 / partial 时
    这句等于把参考答案念了一遍，与「判对不给答案」正面冲突。两个数值本身照旧进
    `quiz_judge_done` 日志（`judge_answer`），排查「12.5 被判成错」不用翻库。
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

    # incorrect：答案式说明本来就该给正确结论，数值核对是它的一部分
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
    """调模型判一道填空 / 简答题；判不出来抛 `JudgeUnavailable`。

    预算 `JUDGE_BUDGET_S` 由**两次尝试共用**（与出题链的 `_ask_json` 同一口径）：
    重试不是「再买一份 10s」，那样最坏情况会变成 20s。
    """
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
            # 两个旁证进日志：「12.5 判对」这类事后排查靠它，不用翻库
            user_value=verdict.user_value,
            reference_value=verdict.reference_value,
        )
        return verdict

    raise JudgeUnavailable(f"判卷返回不可用：{last_error}")
