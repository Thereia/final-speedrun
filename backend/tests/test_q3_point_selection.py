"""Q3 施工单 §6.1 的十八条纯函数验收（`docs/archive/spec-q3-point-selection.md`）。

一条用例钉一条验收项，编号照抄施工单。这批不碰数据库、不碰模型：选点的全部
状态都由调用方算好塞进候选行（`services/point_selection.py` 只吃 dict）。

造数只用一个工厂 `_point()`，因为这一层的契约就是「一行候选」：

============  ==========================================================
键            含义
============  ==========================================================
`point_id`    笔记本级知识点 id（uuid 字符串；同分时按它决胜）
`file_id`     这个点的主证据落在哪份文件（文件因子的键）
`section_idx` 这一节（节因子的键；None 时退回 `page`
`page`        没有节的格式（DOCX / 无结构 PDF）用它当节的身份
`wrong`/`n`   最近 `K=3` 次作答里的错题数与作答数（算 `weak`）
`used_count`  这个点**历史上**一共出过几题（曝光因子）
`sets_since_last_use`  上一次出题离现在几套（0 = 从没出过）
`point_cnt`/`file_cnt`/`sec_cnt`
              **本套**已经出过几题（补缺额重跑时 > 0）
============  ==========================================================

「先跑红」的做法：这个文件先提交过，`services/point_selection.py` 还不存在，
十七条收集期就 ImportError；`#9` 那条另有一段「分组字段正确性」的注记。
"""

from __future__ import annotations

from collections import Counter

import pytest

from services import point_selection as ps

SEED = "q3-acceptance"


def _point(
    point_id: str,
    *,
    file_id: str = "f0",
    section_idx: int | None = 0,
    page: int | None = None,
    wrong: int = 0,
    n: int = 0,
    used_count: int = 0,
    sets_since_last_use: int = 0,
    name: str | None = None,
    heading_path: str | None = None,
    point_cnt: int = 0,
    file_cnt: int = 0,
    sec_cnt: int = 0,
) -> dict:
    return {
        "point_id": point_id,
        "file_id": file_id,
        "section_idx": section_idx,
        "page": page,
        "name": name or f"知识点 {point_id}",
        "heading_path": heading_path,
        "wrong": wrong,
        "n": n,
        "used_count": used_count,
        "sets_since_last_use": sets_since_last_use,
        "point_cnt": point_cnt,
        "file_cnt": file_cnt,
        "sec_cnt": sec_cnt,
    }


def _picked_ids(rows: list[dict]) -> list[str]:
    return [row["point_id"] for row in rows]


# ==========================================================================
# 1. 数量
# ==========================================================================


@pytest.mark.unit
def test_one_returns_exactly_the_requested_count():
    """#1 数量：20 个点、无历史、`M=5` → 恰好 5 个。"""
    points = [_point(f"p{index:02d}") for index in range(20)]

    picked = ps.select_points(points, 5, seed=SEED)

    assert len(picked) == 5


# ==========================================================================
# 2. 本套不重复（倾向，不是硬约束）
# ==========================================================================


@pytest.mark.unit
def test_two_spreads_over_distinct_points_in_one_set():
    """#2 本套不重复（倾向）：全 0.5、20 个点、`M=5` → 5 个互不相同。

    点内 `0.25` 让「刚被选过的点」立刻跌到别人下限之下，所以只要候选比题多，
    同一套里就不会重复；候选不够时它会重复（#10）。
    """
    points = [_point(f"p{index:02d}") for index in range(20)]

    picked = ps.select_points(points, 5, seed=SEED)

    assert len(set(_picked_ids(picked))) == 5


# ==========================================================================
# 2b. 点内缩水的幅度（0.25 的推导，施工单 §1.3）
# ==========================================================================


@pytest.mark.unit
def test_two_b_point_shrink_drops_below_every_rival_after_one_pick():
    """点内 `0.25` 的推导：最强的点选**一次**后就跌破全场下限，下一题只能交给别人。

    `weak` 区间是 `[0.2, 0.8]`（`K=3` + `α=1`），所以「选一次就跌破所有对手」要求
    `0.8 × 缩水 ≤ 0.2`，即缩水 ≤ 0.25。`×0.5` 只减半到 0.4，还能压过 `weak ≤ 0.4`
    的点——同一套里同一个点会连出 2–3 题（施工单 §8 排查顺序第 4 条）。
    """
    lowest = ps.compute_weak(0, 3)
    highest = ps.compute_weak(3, 3)
    assert lowest == pytest.approx(0.2)
    assert highest == pytest.approx(0.8)
    assert highest * ps.POINT_SHRINK <= lowest + 1e-9

    strong = _point("p-a", wrong=3, n=3)
    rival = _point("p-b", wrong=1, n=3)  # weak = 0.4
    assert ps.point_score(strong, point_cnt=1) < ps.point_score(rival)


# ==========================================================================
# 3. 刚考过必排最后（准确形式见施工单 §1.4）
# ==========================================================================

@pytest.mark.unit
def test_three_just_used_point_ranks_last():
    """#3 刚考过必排最后：`weak=0.8` 且上一套刚考过 → 必然排在 `weak ≥ 0.5` 的未考点之后。

    准确形式（§1.4）：`0.8 × decay(1)=0.5 × exposure(1)=0.909 = 0.364`，所以它
    低于**任何** `weak > 0.364` 的未考点；对「从未考过」（`weak=0.5`）必然成立。
    """
    just_used = _point("p-a", wrong=3, n=3, used_count=1, sets_since_last_use=1)
    never = _point("p-b")

    assert ps.point_score(just_used) == pytest.approx(0.8 * 0.5 * (1 / 1.1))
    assert ps.point_score(just_used) < ps.point_score(never)
    assert _picked_ids(ps.select_points([just_used, never], 1, seed=SEED)) == ["p-b"]


# ==========================================================================
# 4. 上两套可以反超
# ==========================================================================


@pytest.mark.unit
def test_four_two_sets_ago_very_weak_point_wins_again():
    """#4 上两套可以反超：`weak=0.8`、上两套考过、`used=1` → `0.8×0.8×0.909 = 0.582` > 0.5。

    `decay(2)` 必须是 0.8 而不是 0.65：只算 decay 时 0.65 也「看起来能反超」，但
    真实管道里上两套考过必然 `used_count ≥ 1`，乘上 `exposure=0.909` 之后
    `0.8 × 0.65 × 0.909 = 0.473 < 0.5`，从来不成立。
    """
    two_sets_ago = _point("p-a", wrong=3, n=3, used_count=1, sets_since_last_use=2)
    never = _point("p-b")

    assert ps.point_score(two_sets_ago) == pytest.approx(0.8 * 0.8 * (1 / 1.1))
    assert ps.point_score(two_sets_ago) > ps.point_score(never)
    assert _picked_ids(ps.select_points([two_sets_ago, never], 1, seed=SEED)) == ["p-a"]


# ==========================================================================
# 5 / 6 / 7. 补弱与覆盖的边界
# ==========================================================================


@pytest.mark.unit
def test_five_one_wrong_answer_is_prioritized():
    """#5 补弱（错 1 次）：A 错 1（`weak=0.67`）、B 从未 → `M=1` 返回 A。"""
    wrong_once = _point("p-a", wrong=1, n=1, used_count=1, sets_since_last_use=3)
    never = _point("p-b")

    assert ps.compute_weak(1, 1) == pytest.approx(2 / 3)
    assert _picked_ids(ps.select_points([wrong_once, never], 1, seed=SEED)) == ["p-a"]


@pytest.mark.unit
def test_six_three_wrong_answers_still_outrank_a_fresh_point():
    """#6 补弱（错 3 次）：`weak=0.8, used=3` → `0.8 × 0.769 = 0.615 > 0.5`，`M=1` 返回 A。

    这是审计 F2 的修复目标：`β=0.2` 时 `exposure(3)=0.625`，`0.8 × 0.625 = 0.50`
    恰好等于未考点，`used=4` 起反被压下去——系统会奖励「错一次」却放弃「一直错」。

    `sets_since_last_use` 取 3：这套数据只钉 `weak × exposure`，`decay` 必须是 1.0
    才看得见那条边界。真实管道里「错 3 次且上一套刚考过」会再乘 `decay(1)=0.5`
    （`0.307`），那时 LRU 规则优先，这是 §1.2 两个维度各管一件事的本意。
    """
    weak_three = _point("p-a", wrong=3, n=3, used_count=3, sets_since_last_use=3)
    never = _point("p-b")

    assert ps.point_score(weak_three) == pytest.approx(0.8 * (1 / 1.3))
    assert ps.point_score(weak_three) > ps.point_score(never)
    assert _picked_ids(ps.select_points([weak_three, never], 1, seed=SEED)) == ["p-a"]


@pytest.mark.unit
def test_seven_seven_uses_yields_to_coverage():
    """#7 覆盖（错 7 次）：`weak=0.8, used=7` → `0.8 × 0.588 = 0.470 < 0.5`，`M=1` 返回 B。"""
    worn_out = _point("p-a", wrong=3, n=3, used_count=7, sets_since_last_use=3)
    never = _point("p-b")

    assert ps.point_score(worn_out) == pytest.approx(0.8 * (1 / 1.7))
    assert ps.point_score(worn_out) < ps.point_score(never)
    assert _picked_ids(ps.select_points([worn_out, never], 1, seed=SEED)) == ["p-b"]


# ==========================================================================
# 8. 覆盖 tiebreak
# ==========================================================================


@pytest.mark.unit
def test_eight_lower_exposure_wins_between_equals():
    """#8 覆盖 tiebreak：都无作答；A 曝光 0、B 曝光 10 → `M=1` 返回 A。

    `decay` 也要相同（B 的 10 次在 3 套之前），否则这题变成在验 LRU。
    """
    fresh = _point("p-a")
    overused = _point("p-b", used_count=10, sets_since_last_use=3)

    assert ps.point_score(fresh) == pytest.approx(0.5)
    assert ps.point_score(overused) == pytest.approx(0.5 * (1 / 2.0))
    assert _picked_ids(ps.select_points([fresh, overused], 1, seed=SEED)) == ["p-a"]


# ==========================================================================
# 9. `M > N` 分布
# ==========================================================================


@pytest.mark.unit
def test_nine_more_quizzes_than_points_rotates_evenly():
    """#9 `M > N`：10 个同分点、`M=20` → 平均每点正好 `20 // 10 = 2` 次，谁也不出热点。

    **施工单写的「每点正好 2 次、没有点被选 3 次」不是对任意 seed 都成立的死保证**：
    第 10 轮与第 20 轮，「出得最少」的点只剩 1 个，`top-2` 必然把某个已经出过 2 次
    的点带进来，随机取 1 时有一半机会选中它。施工单 §4 的原话也正是「每点**约**
    `⌈M/N⌉` 题」。所以这条扫 20 个 seed，钉住真正的不变量：

    - 每次 20 道（`M` 道出得满）
    - 每点至少 1 次、最多 3 次（偏差不超过 1）
    - 平均恰好 2 次（`sum / N`），即没有系统性偏置
    - 至少 7 个点正好 2 次
    """
    points = [_point(f"p{index:02d}") for index in range(10)]

    for index in range(20):
        picked = ps.select_points(points, 20, seed=f"{SEED}-{index}")
        counts = Counter(_picked_ids(picked))

        assert len(picked) == 20, f"seed {index}: 出不满 M 道"
        assert set(counts) == {point["point_id"] for point in points}, "有点一次都没出"
        assert sum(counts.values()) / len(points) == 2
        assert min(counts.values()) >= 1 and max(counts.values()) <= 3
        assert sum(1 for value in counts.values() if value == 2) >= 7


@pytest.mark.unit
def test_nine_b_weak_points_are_not_starved_by_coverage():
    """#9 后半「弱的点不比强的少」：3 个很弱 + 7 个没考过、`M=20` → 弱的平均不少于强的。

    按人头摊，3 个弱点的「应有份额」是 6 道；它们不会因为 `0.25` 缩水而被挤掉。
    """
    weak = [
        _point(f"w{index}", wrong=3, n=3, used_count=2, sets_since_last_use=5)
        for index in range(3)
    ]
    fresh = [_point(f"f{index}") for index in range(7)]

    for index in range(10):
        counts = Counter(
            _picked_ids(ps.select_points(weak + fresh, 20, seed=f"{SEED}-{index}"))
        )
        weak_average = sum(counts[point["point_id"]] for point in weak) / len(weak)
        fresh_average = sum(counts[point["point_id"]] for point in fresh) / len(fresh)
        assert weak_average >= fresh_average, f"seed {index}: 弱点被覆盖挤掉了"


# ==========================================================================
# 10. `N = 1`
# ==========================================================================


@pytest.mark.unit
def test_ten_single_point_fills_the_whole_set():
    """#10 `N = 1`：1 个点、`M=5` → 5 个（全是它）。

    这是「没有硬拦」的直接后果：唯一的点被缩水 4 次、分数掉到 `0.001`，但仍然是
    唯一的候选，照样出得满。生成层要能对同一点出 5 道不同的题（不在这一层的事）。
    """
    only = _point("p-a", wrong=2, n=3, used_count=2, sets_since_last_use=1)

    picked = ps.select_points([only], 5, seed=SEED)

    assert _picked_ids(picked) == ["p-a"] * 5
    assert all(ps.point_score(point) > 0 for point in [only])


# ==========================================================================
# 11. `F > M`
# ==========================================================================


@pytest.mark.unit
def test_eleven_more_files_than_quizzes_covers_distinct_files():
    """#11 `F > M`：6 文件、5 题 → 覆盖 5 份不同文件（文件因子 `0.5` 铺开）。"""
    points = [_point(f"p{index:02d}", file_id=f"f{index}") for index in range(6)]

    picked = ps.select_points(points, 5, seed=SEED)

    assert len({point["file_id"] for point in picked}) == 5


# ==========================================================================
# 12. 文件因子压热点
# ==========================================================================


@pytest.mark.unit
def test_twelve_file_factor_pushes_away_from_a_hot_file():
    """#12 文件因子压热点：同分两点，A 在**本套已出 3 题**的文件里、B 在 fresh 文件里 → `M=1` 返回 B。"""
    hot = _point("p-a", file_id="f0", file_cnt=3)
    fresh = _point("p-b", file_id="f1")

    assert ps.point_score(hot) == pytest.approx(0.5 * 0.5**3)
    assert _picked_ids(ps.select_points([hot, fresh], 1, seed=SEED)) == ["p-b"]


# ==========================================================================
# 13. 节因子顺序
# ==========================================================================


@pytest.mark.unit
def test_thirteen_section_factor_starts_after_the_free_quota():
    """#13 节因子顺序：本套某节出到第 2 题仍然免费，第 3 题起才 `×0.5`。

    施工单的写法是「A 在已出 2 题的节里、B 在 fresh 节里 → 第 2 个选 B」，但
    「免费额度 2」意味着这两个**同分**（都 ×1.0），第 2 个只会按 `point_id` 决胜。
    所以这条钉的是真正生效的那一步：`sec_cnt=2` 与 fresh 同分、`sec_cnt=3` 才
    被压下去，`M=1` 时 B 赢。
    """
    warm = _point("p-a", file_id="f0", section_idx=0, sec_cnt=2)
    fresh = _point("p-b", file_id="f0", section_idx=1, sec_cnt=0)

    assert ps.point_score(warm) == pytest.approx(ps.point_score(fresh))

    third = _point("p-a", file_id="f0", section_idx=0, sec_cnt=3)
    assert ps.point_score(third) == pytest.approx(0.5 * 0.5)
    assert _picked_ids(ps.select_points([third, fresh], 1, seed=SEED)) == ["p-b"]


# ==========================================================================
# 14. 全部已掌握
# ==========================================================================


@pytest.mark.unit
def test_fourteen_all_mastered_degrades_to_rotation():
    """#14 全部已掌握：所有点 `weak=0.2` → 不崩，按 exposure/decay 轮转。"""
    points = [
        _point(f"p{index:02d}", wrong=0, n=3, used_count=index, sets_since_last_use=index)
        for index in range(5)
    ]

    picked = ps.select_points(points, 10, seed=SEED)

    assert len(picked) == 10
    # 从来没出过的点（used_count=0）在头几轮里一定被选中：它的分数最高
    assert "p00" in _picked_ids(picked)[:2]


# ==========================================================================
# 15 / 16. 两条硬性质
# ==========================================================================


@pytest.mark.unit
@pytest.mark.parametrize(
    "overrides",
    [
        {},
        {"wrong": 3, "n": 3, "used_count": 0},
        {"wrong": 3, "n": 3, "used_count": 1000, "sets_since_last_use": 1},
        {"wrong": 0, "n": 3, "used_count": 1000, "sec_cnt": 100, "file_cnt": 100},
        {"point_cnt": 10, "file_cnt": 10, "sec_cnt": 10},
    ],
)
def test_fifteen_score_is_always_positive(overrides):
    """#15 分数恒正：任意输入下 `score > 0`（候选永不为空 → 永远出得满）。"""
    assert ps.point_score(_point("p-a", **overrides)) > 0


@pytest.mark.unit
def test_sixteen_weak_stays_below_one():
    """#16 `weak` 严格小于 1：`compute_weak(1000, 1000) < 1.0`（`α ≥ 1` 的直接后果）。"""
    assert ps.compute_weak(1000, 1000) < 1.0
    assert ps.compute_weak(3, 3) == pytest.approx(0.8)
    assert ps.compute_weak(0, 0) == pytest.approx(0.5)
    assert ps.compute_weak(0, 3) == pytest.approx(0.2)
    # 错题数不该超过作答数（脏数据不能让 weak > 1）
    assert ps.compute_weak(5, 3) <= 0.8


# ==========================================================================
# 17. `topic` 命中加分
# ==========================================================================


@pytest.mark.unit
def test_seventeen_topic_only_boosts_a_match():
    """#17 `topic` 命中加分：点名含 topic 词 → 1.5；不含 → 1.0；`topic=None` → 1.0。"""
    hit = _point("p-a", name="LR 分析表", heading_path="第3章 语法分析 > 3.2 LR")
    miss = _point("p-b", name="词素切分", heading_path="第1章 词法")

    assert ps.topic_factor(hit, "LR 分析") == pytest.approx(1.5)
    assert ps.topic_factor(miss, "LR 分析") == pytest.approx(1.0)
    assert ps.topic_factor(hit, None) == pytest.approx(1.0)
    assert ps.topic_factor(hit, "   ") == pytest.approx(1.0)
    # 加分只影响排序倾向，不排除不匹配的点：20 轮下来两个都在（都还是候选）
    assert ps.point_score(hit, topic="LR 分析") > ps.point_score(miss, topic="LR 分析")
    picked = ps.select_points([hit, miss], 20, seed=SEED, topic="LR 分析")
    assert set(_picked_ids(picked)) == {"p-a", "p-b"}


# ==========================================================================
# 18. 确定性
# ==========================================================================


@pytest.mark.unit
def test_eighteen_same_inputs_and_seed_give_the_same_picks():
    """#18 确定性：相同 `(输入, seed)` 两次输出相同；不同 seed 允许不同。"""
    points = [_point(f"p{index:02d}") for index in range(8)]

    first = _picked_ids(ps.select_points(points, 6, seed=SEED))
    again = _picked_ids(ps.select_points(points, 6, seed=SEED))

    assert first == again
    # 种子真的进了随机数：换种子至少有一条用例上不一样（`top-2` 里各占一半）
    assert any(
        _picked_ids(ps.select_points(points, 6, seed=f"other-{index}")) != first
        for index in range(4)
    )


@pytest.mark.unit
def test_eighteen_b_seed_helper_is_stable_across_runs():
    """#18 确定性（前半）：`selection_seed` 只依赖入参，不含 `hash()` 这类进程盐。"""
    seed = ps.selection_seed(user_id="u1", notebook_id="n1", set_no="s1")

    assert seed == ps.selection_seed(user_id="u1", notebook_id="n1", set_no="s1")
    assert seed != ps.selection_seed(user_id="u1", notebook_id="n1", set_no="s2")

