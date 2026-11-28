"""按知识点选点：补弱 + 覆盖 + 随机（施工单 `docs/archive/spec-q3-point-selection.md` §1）。

这个模块**只做算术**：一行候选进来，一个分数出去；`select_points` 迭代 `M` 次，
每次取最高分的 `TOP_K` 个再随机挑 1 个。没有任何 SQL、没有任何模型调用，也没有
一条 `if 超限就排除` 的分支——所有约束都是乘性因子：

```
score = weak × decay(套龄) × exposure(曝光) × topic因子
      × 0.25 ** 本套该点已出题数
      × 0.50 ** 本套该文件已出题数
      × 0.50 ** max(0, 本套该节已出题数 - 2)
```

缩水自然产生轮转、跨文件铺开、同节不挤。**分数恒为正**（§1.4 ②），所以候选
永远不为空、永远出得满 `M` 道：这就是「没有硬拦也没有边界」的根本原因。

候选行由调用方（`services/quiz_generation_service.py` 的选点 SQL）给出，键见
`tests/test_q3_point_selection.py` 开头的表。本套已出题数（`point_cnt` /
`file_cnt` / `sec_cnt`）也从候选行读：同一文件/同一节的所有候选必须带**同一个**
初值（它们本来就是同一个计数）。
"""

from __future__ import annotations

import random

# ----------------------------------------------------------------------
# 参数（§3）。标「有推导」的不许随手改，改了先读施工单那一行。
# ----------------------------------------------------------------------

# Laplace 平滑的伪计数。`α = 1` 同时给两件事：未知 = (0+1)/(0+2) = 0.5；
# 且 `weak ∈ (0, 1)`（`α ≥ 1` 时恒 > 0，`α > 0` 时严格 < 1）。**不许降到 0**：
# 降到 0 会让「3 次全对」变成 0 分，`weak > 0` 那条保证当场失效。
ALPHA = 1.0

# 薄弱信号的窗口：只看这个点**最近** K 次作答（施工单 §3.3，暂定无依据）。
# 它同时决定 `weak` 的取值范围：`n ≤ K = 3`，于是 `weak ∈ [0.2, 0.8]`——点内
# `0.25` 那个数就是从这里来的。窗口由 SQL 取（`rn <= :window`），不在这一层算。
WEAKNESS_WINDOW = 3

# 套龄衰减（LRU）。只认「上一套 / 上两套 / 更久」，三档查表，不做指数形式。
# `decay(1)=0.5`：要保住「刚考过严格排在未考点之后」——`0.5 × max(weak)=0.8 ×
# max(exposure)=1.0 = 0.4 < 0.5`。`decay(2)=0.8`：要让「上两套 + 很弱」能反超
# 未考点，须 > 0.75（`0.8 × 0.8 × 0.909 = 0.582 > 0.5`）。
DECAY_LAST_SET = 0.5
DECAY_TWO_SETS = 0.8
STALE_SETS = 3  # ≥ 这么多套没考过，套龄不再扣分

# 曝光衰减（LFU）：`1 / (1 + 0.1 × used_count)`。
# `β = 0.1` 是审计反推的：「错 3 次」（`weak=0.8`）还优先于未考点，须
# `0.8 / (1+3β) > 0.5` ⟹ `β < 0.2`；取 0.1 留余量，`used=7` 才让位给覆盖
# （`0.8 × 0.588 = 0.470`）。**β 大了会变成「我又错了它反而不考了」。**
EXPOSURE_BETA = 0.1

# 三个套内因子（§1.3）。点内 `0.25 ≈ min_weak / max_weak = 0.2 / 0.8`：
# 一个最弱的点被选一次就跌破所有对手的下限（`×0.5` 只减半，压不住 `weak=0.2`）。
POINT_SHRINK = 0.25
FILE_SHRINK = 0.5
# 节的免费额度：同一节出到第 2 题仍不扣分，第 3 题起每多 1 题 `×0.5`。
SECTION_FREE_QUOTA = 2
SECTION_SHRINK = 0.5

# 取前 k 再随机（randomesque 的退化版）。同分按 `point_id` 决胜；`notebook_knowledge_points.id`
# 是 uuid（随机），所以冷启动同分时不会退化成「上传顺序优先」的固定偏置。
TOP_K = 2

# `topic` 命中加分（暂定，§3.4）：只做倾向，不做过滤，匹配不上就是 1.0。
TOPIC_BOOST = 1.5


# ----------------------------------------------------------------------
# 单点因子
# ----------------------------------------------------------------------


# 已知的粗糙处（Q4 起才存在，**不要当 bug 来修**）：简答题的 `partial`
# （「命中 2/3 条要点」）与「一条要点都没写出来」在这里同权——判定落库时 `is_correct`
# 是 bool，`partial` 与 `incorrect` 都记 False，喂给下面的 `wrong` 的就是同一个数。
# 代价是「答对一半」的知识点被当成「完全不会」，选点会更偏向它。这一版接受：
# 要区分得给 `partial` 单开一列（施工单 §9 明确不做），而 `judge_reason` 里那句
# 「命中 X/Y」只有人看得懂，SQL 数不出来。
def compute_weak(wrong: int, n: int) -> float:
    """平滑错误率：`(wrong + α) / (n + 2α)`。

    没作答（`n=0`）= 0.5，跟「对一半」同分；`n ≤ K = 3`，所以 `weak ∈ [0.2, 0.8]`
    ——这就是点内 `0.25` 那个数的依据。错题数超过作答数（脏数据）按作答数封顶：
    `weak` 一旦越过 1，`stronger` 那条 tie-break 与整条排序都会失真。
    """
    attempts = max(int(n or 0), 0)
    misses = min(max(int(wrong or 0), 0), attempts)
    return (misses + ALPHA) / (attempts + 2 * ALPHA)


def decay(sets_since_last_use: int) -> float:
    """套龄衰减：上一套 0.5、上两套 0.8、其余（从没出现 / ≥3 套）1.0。

    `decay(0)` 与 `decay(1)` 是**相反**的意思：`0` = 从未出现（不扣分），
    `1` = 上一套刚考过（扣一半）。SQL 里 `set_index` 是 `1 = 最新`，
    `COALESCE(MIN(set_index), 0)` 天然给出这个映射。
    """
    value = max(int(sets_since_last_use or 0), 0)
    if value == 1:
        return DECAY_LAST_SET
    if value == 2:
        return DECAY_TWO_SETS
    return 1.0


def exposure(used_count: int) -> float:
    """曝光衰减：一共出过多少题（LFU）。与 `decay` 不重复——一个「每 3 套用一次、
    从不缺席」的点能躲过 `decay`，躲不过 `exposure`。"""
    return 1.0 / (1.0 + EXPOSURE_BETA * max(int(used_count or 0), 0))


def topic_factor(point: dict, topic: str | None) -> float:
    """用户填的方向只做加分，不做过滤：匹配不上就是 1.0。

    **匹配方式粗糙（分词后子串匹配），暂定**：它的作用是「想让题目偏某章时更容易
    命中」，不是「只考那一章」。所以界面文案写的是「只影响倾向，不限制范围」。
    """
    words = (topic or "").split()
    if not words:
        return 1.0
    haystack = f"{point.get('name') or ''} {point.get('heading_path') or ''}"
    return TOPIC_BOOST if any(word in haystack for word in words) else 1.0


def section_key(point: dict) -> tuple[str, int | None]:
    """「哪一节」的身份：`(文件 id, 节号)`；没有结构时退回页号（与老 `_unit_key` 同口径）。

    只按 `section_idx` 分组会把 DOCX 与无结构 PDF 的整份文件挤成同一节，节因子就
    成了「每份文件最多 2 题」——那是文件因子的事，不是节的事。
    """
    if point.get("section_idx") is not None:
        return (str(point.get("file_id")), int(point["section_idx"]))
    page = point.get("page")
    return (str(point.get("file_id")), int(page) if page is not None else 0)


def point_score(
    point: dict,
    *,
    point_cnt: int | None = None,
    file_cnt: int | None = None,
    sec_cnt: int | None = None,
    topic: str | None = None,
) -> float:
    """一个候选的分数（§1）。全乘性：没有分支，没有上限，恒为正。

    三个 `*_cnt` 不传时取候选行自带的值（本套已出题数就是这么进候选的）；
    `select_points` 每一轮传自己维护的活计数器。
    """
    if point_cnt is None:
        point_cnt = point.get("point_cnt") or 0
    if file_cnt is None:
        file_cnt = point.get("file_cnt") or 0
    if sec_cnt is None:
        sec_cnt = point.get("sec_cnt") or 0
    return (
        compute_weak(point.get("wrong", 0), point.get("n", 0))
        * decay(point.get("sets_since_last_use", 0))
        * exposure(point.get("used_count", 0))
        * topic_factor(point, topic)
        * POINT_SHRINK ** max(int(point_cnt), 0)
        * FILE_SHRINK ** max(int(file_cnt), 0)
        * SECTION_SHRINK ** max(int(sec_cnt) - SECTION_FREE_QUOTA, 0)
    )


# ----------------------------------------------------------------------
# 选点
# ----------------------------------------------------------------------


def selection_seed(*, user_id: str, notebook_id: str, set_no: str) -> str:
    """这套卡的随机种子：只依赖入参，不用 `hash()`（它有进程盐，重启就变）。"""
    return f"{user_id}|{notebook_id}|{set_no}"


def select_points(
    candidates: list[dict],
    count: int,
    *,
    seed: str,
    topic: str | None = None,
) -> list[dict]:
    """迭代 `count` 次：算分 → 取前 `TOP_K` → 随机 1 个 → 相关计数 +1。

    每一轮的随机数都从 `(seed, 第几轮)` 现开，所以同一份输入 + 同一个 seed 得到
    同一串结果，而且结果与「候选有多少个」无关（候选变了，种子不变）。

    返回值长度恒等于 `count`（`count > 0` 且候选非空）；候选为空才返回空列表。
    同一个点在 `count > 候选数` 时会被选中多次——§4 明确「不 partial、不拒绝」。
    """
    points = list(candidates)
    if not points or count <= 0:
        return []

    # 本套已出题数从候选行带到局部计数器：同一文件/节的所有候选带同一个初值
    point_cnt = {_point_id(point): int(point.get("point_cnt") or 0) for point in points}
    file_cnt: dict[str, int] = {}
    sec_cnt: dict[tuple[str, int | None], int] = {}
    for point in points:
        file_cnt.setdefault(str(point.get("file_id")), int(point.get("file_cnt") or 0))
        sec_cnt.setdefault(section_key(point), int(point.get("sec_cnt") or 0))

    picked: list[dict] = []
    for round_no in range(1, count + 1):
        scores = {
            _point_id(point): point_score(
                point,
                point_cnt=point_cnt.get(_point_id(point), 0),
                file_cnt=file_cnt.get(str(point.get("file_id")), 0),
                sec_cnt=sec_cnt.get(section_key(point), 0),
                topic=topic,
            )
            for point in points
        }
        # 分数降序 → point_id 升序决胜（uuid，与上传顺序无关）
        ranked = sorted(
            points, key=lambda point: (-scores[_point_id(point)], _point_id(point))
        )
        top = ranked[:TOP_K]
        rng = random.Random(f"{seed}|{round_no}")
        chosen = top[rng.randrange(len(top))]

        picked.append(chosen)
        point_id = _point_id(chosen)
        point_cnt[point_id] = point_cnt.get(point_id, 0) + 1
        file_id = str(chosen.get("file_id"))
        file_cnt[file_id] = file_cnt.get(file_id, 0) + 1
        key = section_key(chosen)
        sec_cnt[key] = sec_cnt.get(key, 0) + 1

    return picked


def _point_id(point: dict) -> str:
    return str(point.get("point_id"))
