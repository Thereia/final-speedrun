"""试题集三态判定与迁移表：纯函数，不碰库。

规格（docs/quiz-set-design.md §3）把口径写死了，这里逐条钉住：
generated == requested → completed；0 < generated < requested → partial；
generated == 0 → failed。另钉「表外迁移一律不在集合里」，服务层的
transition() 就靠这张表拒绝 completed → running 这类回退。
"""

from __future__ import annotations

import pytest

from domain import (
    QUIZ_SET_COMPLETED,
    QUIZ_SET_FAILED,
    QUIZ_SET_INTERRUPTED,
    QUIZ_SET_PARTIAL,
    QUIZ_SET_PENDING,
    QUIZ_SET_RUNNING,
    QUIZ_SET_STATUSES,
    QUIZ_SET_TRANSITIONS,
    quiz_set_terminal_status,
)


@pytest.mark.unit
@pytest.mark.parametrize(
    "generated, requested, expected",
    [
        (3, 3, QUIZ_SET_COMPLETED),  # 全出成
        (1, 3, QUIZ_SET_PARTIAL),  # 出成一部分
        (2, 3, QUIZ_SET_PARTIAL),
        (0, 3, QUIZ_SET_FAILED),  # 一道都没出成
        (1, 1, QUIZ_SET_COMPLETED),
        (0, 1, QUIZ_SET_FAILED),
    ],
)
def test_terminal_status_covers_the_three_verdicts(generated, requested, expected):
    """三态判定：边界值都点名，不给「差不多」的余地。"""
    assert quiz_set_terminal_status(generated, requested) == expected


@pytest.mark.unit
def test_every_terminal_verdict_is_a_known_status():
    """判定结果必须落在词表里，否则库里会存进一个前端渲染不出的状态。"""
    assert {QUIZ_SET_COMPLETED, QUIZ_SET_PARTIAL, QUIZ_SET_FAILED} <= set(
        QUIZ_SET_STATUSES
    )


@pytest.mark.unit
def test_allowed_transitions_match_the_spec_table():
    """规格 §3 的迁移表逐条对齐；多一条就是偷偷放开了一条路径。

    R2 加了唯一一条新边 `running → pending`：只有收敛循环的「回收」用它
    （租约过期、题没出够 → 放回待处理并退避），用户重试走的仍是
    `partial/failed/interrupted → running`。
    """
    assert QUIZ_SET_TRANSITIONS == frozenset(
        {
            (QUIZ_SET_PENDING, QUIZ_SET_RUNNING),
            (QUIZ_SET_RUNNING, QUIZ_SET_COMPLETED),
            (QUIZ_SET_RUNNING, QUIZ_SET_PARTIAL),
            (QUIZ_SET_RUNNING, QUIZ_SET_FAILED),
            (QUIZ_SET_RUNNING, QUIZ_SET_INTERRUPTED),
            (QUIZ_SET_RUNNING, QUIZ_SET_PENDING),
            (QUIZ_SET_FAILED, QUIZ_SET_RUNNING),
            (QUIZ_SET_PARTIAL, QUIZ_SET_RUNNING),
            (QUIZ_SET_INTERRUPTED, QUIZ_SET_RUNNING),
        }
    )


@pytest.mark.unit
def test_terminal_states_never_go_back_to_running():
    """completed 是终态：回退到 running 既不在表里，也不该被任何人需要。"""
    for terminal in (QUIZ_SET_COMPLETED,):
        assert (terminal, QUIZ_SET_RUNNING) not in QUIZ_SET_TRANSITIONS
