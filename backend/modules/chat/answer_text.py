"""答案与题干的文本归一化：判分一个入口、查重一个入口，共内核不共名字。

## 为什么需要它

判分原来是 `user_answer.strip().lower() == correct_answer.strip().lower()`（文本全等），
而出题 prompt 的示例教的正是 `options: ["A) 属性值必须是原子的", …]` + 裸的
`correct_answer`。前端提交的是被点中的选项原文，于是「选中正确选项」被记为错。

这是现在就能踩到的 bug，不是理论问题：示例里写着错误写法，模型照抄的概率很高。
prompt 侧只能降低概率（§9.1 加了禁令），判分侧才是根治。

## 两个函数为什么不合一个

判分要剥的是**选项前缀**（`A)` / `（A）` / `①`），查重要剥的是**题号**（`1.` /
`（1）` / `一、`）。两套规则不同，共用一个名字的话，以后调判分口径会顺手改掉查重。
所以：共内核（`_to_halfwidth` / `_squeeze`），不共名字。

## 边界：只在行首、只剥一次、只剥看起来像前缀的

`_focus` 里的三条规则写死了这一点：`答案里的（A）不动`，行首的 `A)` 剥掉。误剥的
代价是零——判分两侧用**同一个** `normalize_answer`，两边都带 `A)` 时会被同样剥掉，
比较结果不变；只有「一侧有前缀、另一侧没有」会变，而那正是要修的那一类。
"""

from __future__ import annotations

import re

# 行首的选项标记：`A)` / `a.` / `（A）` / `(1)` / `①` / `A、`。
# 两条备选分开写：带分隔符的普通字母数字，和不带分隔符的圈码（`①原子`）。
_OPTION_PREFIX = re.compile(
    r"^(?:"
    r"[（(]?[A-Za-z1-9①-⑳][）)．.、:：]\s*"
    r"|[①-⑳]\s*"
    r")"
)

# 行首的题号：`1.` / `（1）` / `一、` / `第 3 题`。只在这里用，判分不剥它。
_QUESTION_PREFIX = re.compile(
    r"^(?:"
    r"第\s*[0-9]+\s*题\s*[、.．:：]?\s*"
    r"|[（(]\s*(?:[0-9]+|[一二三四五六七八九十]+)\s*[)）]\s*"
    r"|[0-9]+\s*[、.．)）:：]\s*"
    r"|[一二三四五六七八九十]+\s*[、.．:：]\s*"
    r")"
)

# 全角 → 半角：U+FF01–U+FF5E 与 ASCII 相差 0xFEE0，全角空格单列。
# 不用 `unicodedata.normalize("NFKC")`：它顺手把 `①` 折成 `1`，那是「改字符」而不是
# 「统一宽度」，而圈码本身是前缀规则要认的东西。
_FULLWIDTH = {code: code - 0xFEE0 for code in range(0xFF01, 0xFF5F)}
_FULLWIDTH[0x3000] = 0x20


def _to_halfwidth(text: str) -> str:
    return text.translate(_FULLWIDTH)


def _squeeze(text: str) -> str:
    """去掉全部空白与标点再 casefold：`\\W` 在 str 模式下保留汉字与字母数字。"""
    return re.sub(r"[\W_]+", "", text).casefold()


def strip_option_prefix(text: str) -> str:
    """剥掉**行首**的选项标记，只剥一次；中缀出现不动。"""
    return _OPTION_PREFIX.sub("", text or "", count=1)


def strip_question_prefix(text: str) -> str:
    """剥掉**行首**的题号，只剥一次；题干中间出现的编号不动。"""
    return _QUESTION_PREFIX.sub("", text or "", count=1)


def normalize_answer(text: str | None) -> str:
    """判分用：剥选项前缀 → 全角转半角 → 去空白与标点 → casefold。"""
    return _squeeze(_to_halfwidth(strip_option_prefix(text or "")))


def normalize_question(text: str | None) -> str:
    """查重用：去题号前缀 → 去空白标点 → 全角转半角 → casefold。

    顺序与 `normalize_answer` 不同是照施工单 §8.2 写的：判分先剥前缀（那时前缀还是
    全角形态也要认），查重先剥题号（题号里可能有全角括号）。
    """
    return _squeeze(_to_halfwidth(strip_question_prefix(text or "")))
