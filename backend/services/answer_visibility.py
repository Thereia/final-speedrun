"""判完之后「给不给答案」：四个出口共用的唯一判据（Q5b §1.1）。

## 一张表

| 题型 / 结论 | `correct_answer` | `explanation` |
|---|---|---|
| 选择题（判对判错都给） | 给 | 给（解析） |
| 填空 / 简答 · `incorrect` | 给 | 不给 |
| 填空 / 简答 · `correct` | 不给 | 不给 |
| 填空 / 简答 · `partial` | 不给 | 不给 |
| 填空 / 简答 · 判卷失败 | 不给 | 不给 |

选择题是唯一「永远给答案」的一档：它提交时就判完了，答案本身就是选项里的一项，
藏起来没有意义；解析也只在选择题上给——填空的 `quizzes.explanation` 是**出题时的
评分要点**，贴回页面等于泄题。

## 分叉按 `judge_verdict`，不按 `is_correct`

`partial` 落 `is_correct = false`（统计口径不变），展示上却是「小错」：它既不该像
判错那样念出参考答案，也不该像判对那样什么都没有——「缺哪条要点」在
`judge_reason` 里。用布尔分叉会把 partial 划进「判错」，答案就漏了。

## 为什么单独一个模块

答案有四个出口：提交响应（`quiz_submission_service`）、详情 `latest_attempt`、
答题历史列表、重判响应（`api/quiz_sets.py`）。判据写两遍，两处就会在某个分支上
分叉，而分叉的表现是「刷新前给了答案、刷新后没给」——用户只会当成 bug 报。
四个出口都调这里的函数，口径只活在这一份。
"""

from __future__ import annotations

from services.quiz_judge_service import VERDICT_INCORRECT

# 唯一**不**过模型的题型（与 `quiz_submission_service` 用的是同一个词）。
# 它在这里也有一份含义：这是唯一「答案在选项里」的题型。
SINGLE_CHOICE = "single_choice"


def reveals_answer(quiz_type: str | None, judge_verdict: str | None) -> bool:
    """这道题的参考答案能不能给用户看。

    选择题：能（答案就是选项之一，提交时已判完）。
    其余题型：只有判错才给（那时给答案是对的，理由本身就是答案式说明）。
    """
    if quiz_type == SINGLE_CHOICE:
        return True
    return judge_verdict == VERDICT_INCORRECT


def reveals_explanation(quiz_type: str | None, *, answered: bool) -> bool:
    """能不能给解析：只有选择题，且**已作答**。

    未作答给解析等于泄题（解析会说为什么这个选项对）。填空 / 简答一律不给：
    它们没有「解析」，`quizzes.explanation` 存的是出题时的评分要点。
    """
    return answered and quiz_type == SINGLE_CHOICE
