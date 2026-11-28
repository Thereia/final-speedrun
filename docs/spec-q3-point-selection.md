# Q3 施工单：按知识点选点（补弱 + 覆盖 + 随机）v4

> 2026-11-28。**不新增迁移、不建新表、没有硬性拦截。**
> 上游：S5 已合并。机制依据 `docs/research/research-practice-selection.md`；算法经 `astra-cases` 四轮裁决。

---

## 0. 一句话

**选点单位从「节」换成「知识点」；所有约束都是乘性因子，没有一条硬拦。**

每个点有一个分数，每选走一道题，相关的分数就按比例缩水。缩水自然产生轮转、跨文件铺开、同节不挤；**不需要任何 `if 超出上限就排除` 的分支**。

### 0.1 v4 相对 v3 改了什么

| | v3 | v4 |
|---|---|---|
| 每点每题量上限 | **硬上限 1 题** | **无上限**，改成本套内每选一次 ×0.25 |
| 每节 ≤2 题 | 装配硬检查 + 事后回填 | **软因子**：超过 2 题后每题 ×0.5 |
| 每文件 ≥1 题 | 硬约束（带 `F <= m` 前提、`F > m` 退化） | **软因子**：本套该文件每出 1 题 ×0.5 |
| 已掌握特判 | `weak = 0` 压底 | **删除**（平滑 weak 永不为 0，天然压底） |
| 选点方式 | 一次选出 m 个 | **迭代 m 次**，每次从 top-2 里随机 1 个 |
| 候选不够的级联放宽 | 有 | **不存在**（分数恒正，候选永远非空） |

**结果：`M > N`、`N = 1`、`F > M`、全部已掌握、全部同分——五类边界全部自然消解，没有一行特例代码。**

### 0.2 依据分档

| 部分 | 依据 |
|---|---|
| 冷却 / 曝光 / 内容平衡 | CAT 的 exposure control、content balancing 的**退化版** |
| `α = 1`、`weak` 未知 = 0.5 | **有推导**：Laplace 平滑；且保证 `weak < 1` |
| `decay(上一套) = 0.5` | **有推导**：保住「刚考过严格排在任何未考过之后」的最大值 |
| 点内 `0.25` | **有推导**：`≈ min_weak / max_weak = 0.2 / 0.8`，选过的点直接跌破对手下限 |
| `decay(上两套) = 0.65`、`β = 0.2`、`k = 2`、文件 `0.5` | **暂定，无实验依据** |
| 「最近 K 次错误率」当薄弱信号 | **无对应物**。CAT 用 IRT 能力估计 θ̂；我们的题现生成、没有校准难度 |
| 不拟合 FSRS / BKT / IRT | 明确不做：题无稳定身份、历史近 0 |

---

## 1. 算法

```
select_questions(notebook_id, user_id, M, set_no) -> list[point]

① 派生状态（一条 SQL，见 §2）
   rows[p] = { weak, n, used_count, sets_since_last_use }
   weak 在 Python 里算：weak = (wrong + ALPHA) / (n + 2*ALPHA)

② 初始化本套计数
   point_cnt = {}      # 本套内每个点已出几题
   file_cnt  = {}      # 本套内每个文件已出几题
   sec_cnt   = {}      # 本套内每个节已出几题

③ 迭代 M 次
   for i in 1..M:
       for p in 所有点:
           score[p] = weak(p)
                    × decay(sets_since_last_use(p))
                    × exposure(used_count(p))
                    × 0.25 ** point_cnt[p]
                    × 0.50 ** file_cnt[file(p)]
                    × 0.50 ** max(0, sec_cnt[section(p)] - 2)
       topk = 分数最高的 k=2 个（同分按 point_id 决胜）
       q = 用 seed(user_id, notebook_id, set_no, i) 从 topk 里随机取 1
       picked.append(q)
       point_cnt[q] += 1; file_cnt[file(q)] += 1; sec_cnt[section(q)] += 1

④ 返回 picked
```

**没有上限、没有排除、没有回退**。每一步只是"算分、取前 2、随机 1、把相关的分数缩水"。

### 1.1 `weak`：Laplace 平滑

```
weak = (wrong + 1) / (n + 2)

n=0        → 0.50   未知，公式自然给出（不用特判）
n=1 全错   → 0.67
n=1 全对   → 0.33
n=3 错 3   → 0.80
n=3 错 0   → 0.20
```

**因为窗口 `K = 3`，所以 `n ≤ 3`，于是 `weak ∈ [0.2, 0.8]`。** 这个区间是 §1.3 那个 `0.25` 的依据。

**两条硬性质**（后面两条保证依赖它们）：

```
① ALPHA > 0 时 weak 严格小于 1
② α ≥ 1 时 weak 恒大于 0（不会出现 score = 0）
```

### 1.2 三个跨套因子

```
decay(sets_since_last_use)：
  1（上一套出现过）   → 0.50
  2（上两套出现过）   → 0.65
  0（从未出现）或 ≥3  → 1.00

exposure(used_count) = 1 / (1 + 0.2 × used_count)
  0 次 → 1.00
  1 次 → 0.83
  5 次 → 0.50
  10 次 → 0.33
```

**两个维度不重复**：

```
decay     管 recency    多久没考了   → LRU，管轮转
exposure  管 frequency  总共考几次   → LFU，管别反复锤同一个
```

一个"每 3 套用一次、从不缺席"的点能完全躲过 `decay`（套龄恒在 1/2/3 循环），但躲不过 `exposure`。工业实现（Redis 的 `lfu-decay-time`、Caffeine 的窗口 + sketch）都是两个都留。

**`decay` 的 0 与 1 语义必须分清**（v3 的 bug）：

```
sets_since_last_use = 0  →  从未出现过   → decay 1.00
sets_since_last_use = 1  →  上一套出现过 → decay 0.50
```

SQL 里 `set_index` 是 `1 = 最新`，所以 `COALESCE(MIN(set_index), 0)` 天然给出这个映射。

### 1.3 三个套内因子

```
点：本套该点每出 1 题  ×0.25
文件：本套该文件每出 1 题  ×0.50
节：本套该节超过 2 题后，每多 1 题  ×0.50
```

**点为什么是 0.25 而不是 0.5**：

```
weak 区间 [0.2, 0.8]，最弱 / 最不弱 = 4 倍
×0.5 只减半 → 一个 weak=0.8 的点选一次后是 0.4，仍压过所有 weak=0.2 的点
            → 连选 3 次的概率约 12%
×0.25 → 0.8 → 0.2 → 0.05，选过一次就跌破所有对手的下限
      → 最多 2 次、通常 1 次
```

**点/文件/节三个粒度用同一个机制**：选过就缩水。不是三条规则，是同一个因子的三种作用域。

### 1.4 两条保证（v4 仍然成立）

**① 「刚考过的点严格排在所有从未考过的点之后」**

```
score(刚考过) = weak × 0.5 × exposure < 0.5
score(从未)   = weak × 1.0 × 1.0 ≤ 0.8，但同档比较时取 weak 中位
```

严格说的那条是：`weak × 0.5 × exposure < 0.5 × 1.0 × 1.0`。因为 `weak < 1`、`exposure ≤ 1`，左边严格小于 0.5；从未考过的点的 `exposure = 1`、`decay = 1`，所以它至少是 `weak(从未) = 0.5`。

**`exposure` 只会把左边压得更小，不会破坏这条。**

**前提：`ALPHA ≥ 1`，不许降到 0。**

**② 「分数恒为正」**

```
weak > 0（α ≥ 1）、decay > 0、exposure > 0、三个套内因子 > 0
→ score 恒 > 0
→ 候选永远非空，永远出得满 M 道
```

这就是"没有硬拦也没有边界"的原因。

---

## 2. 状态：不建表，全部派生

### 2.1 派生 SQL（列名已按 `storage/models.py` 核过）

```sql
WITH sets_ordered AS (
  SELECT id,
         ROW_NUMBER() OVER (ORDER BY created_at DESC, id DESC) AS set_index  -- 1 = 最新
    FROM quiz_sets
   WHERE notebook_id = :nid
),
attempts AS (
  SELECT q.knowledge_point_id AS point_id,
         h.is_correct,
         ROW_NUMBER() OVER (
           PARTITION BY q.knowledge_point_id
           ORDER BY h.created_at DESC, h.attempt_number DESC
         ) AS rn
    FROM user_quiz_history h
    JOIN quizzes q ON q.id = h.quiz_id
   WHERE h.user_id = :uid
     AND h.notebook_id = :nid
     AND h.judge_status = 'done'
     AND q.knowledge_point_id IS NOT NULL
),
recent AS (
  SELECT point_id,
         SUM(CASE WHEN NOT is_correct THEN 1 ELSE 0 END) AS wrong,
         COUNT(*) AS n
    FROM attempts
   WHERE rn <= :K
   GROUP BY point_id
),
used AS (
  SELECT k.point_id,
         MIN(so.set_index) AS sets_since_last_use,   -- NULL → 0（从未）
         COUNT(*)          AS used_count
    FROM quiz_set_knowledge_points k
    JOIN sets_ordered so ON so.id = k.set_id
   WHERE k.point_id IS NOT NULL
   GROUP BY k.point_id
)
SELECT nkp.id                              AS point_id,
       COALESCE(r.wrong, 0)                AS wrong,
       COALESCE(r.n, 0)                    AS n,
       COALESCE(u.sets_since_last_use, 0)  AS sets_since_last_use,
       COALESCE(u.used_count, 0)           AS used_count
  FROM notebook_knowledge_points nkp
  LEFT JOIN recent r ON r.point_id = nkp.id
  LEFT JOIN used   u ON u.point_id = nkp.id
 WHERE nkp.notebook_id = :nid
```

**点的 `file_id` 与 `section` 也要一起出来**（套内文件因子、节因子要用）。取法：从该点的证据块 `chunks` 上取 `file_id` / `section_idx`（`ORDER BY chunk_index` 取第一条）。

`weak`、`score`、排序、随机都在 Python 里算。

### 2.2 不存表的两个代价

**① P1 之前的老行**（`quiz_set_knowledge_points.point_id` 为 NULL）进不了 per-point 统计。**接受**，不回填。

**② 规模上去会慢**：单笔记本点数 > 500 **或** 单用户历史 > 10 万行，同时成立才建缓存表。

---

## 3. 参数

| 参数 | 值 | 来源 |
|---|---|---|
| `ALPHA` 平滑 | **1** | **有推导**：未知 = 0.5；且保证 `weak < 1`（§1.4 ①）与 `weak > 0`（§1.4 ②）。**不许降到 0** |
| `K` 窗口 | **3** | **暂定**。取 K=3 才使 `weak ∈ [0.2, 0.8]`，进而推出点内 `0.25` |
| `decay(1)` | **0.5** | **有推导**：保住「刚考过 < 从未考过」的最大值 |
| `decay(2)` | **0.65** | **暂定**（0.8 会让弱项反超未考过的） |
| `β` exposure | **0.2** | **暂定**。half-life = 5 次；调大 → 更偏向覆盖，调小 → 更偏向重测弱项 |
| `k` top-k | **2** | **暂定** |
| 点内 base | **0.25** | **有推导**：`≈ min_weak/max_weak = 0.2/0.8` |
| 文件内 base | **0.50** | **暂定** |
| 节免费额度 / base | **2 题 / 0.50** | **有依据**：沿用 Q1 的「每节最多 2 题」，软化成惩罚 |
| 掌握阈值 | **删除** | 平滑 weak 永不为 0，天然压底不排除；写成硬 0 会杀掉 exposure 轮转 |

**除标注「有推导 / 有依据」的四项外，其余都无实验依据。文档里不许写成「根据经验」。**

---

## 4. 五类边界（全部自然消解，没有特例代码）

| 边界 | 实际行为 |
|---|---|
| `M > N`（10 点要 20 题） | 前 10 轮各点 1 题；之后所有点都被 `0.25` 缩过水、回到同一量级 → 按 weak 再轮一遍。每点约 `⌈M/N⌉` 题，弱的 +1。**不用 partial、不用拒绝建卡** |
| `N = 1` | M 轮全选同一个点 → M 道同点题。不崩。**生成层要能对同一点出 M 道不同的题**，不能就在生成层降 M |
| 全部已掌握 | weak 都小但非 0 → 排序退化为 `exposure × decay` → 覆盖轮转。不崩，"补弱"空转本就是对的 |
| 所有点同分（冷启动） | 全部 0.5 → top-2 按 point_id 决胜 + 随机 → 本套内"选过就缩水"保证不重复，跨套靠 decay/exposure 轮转 |
| `F > M`（6 份文件 5 题） | 文件因子让每题尽量落不同文件 → 最多覆盖 M 份，其余空着。**原来那条"每文件 ≥1"的无解前提自动消失** |

---

## 5. 要改的代码点

| 位置 | 改什么 |
|---|---|
| 新模块 `services/point_selection.py` | 纯函数：`compute_weak`、`decay`、`exposure`、`score`、`select_points`。不碰 DB |
| `quiz_generation_service.py` 新增 `_select_points_sql` | §2.1 那条 SQL（含点的 file_id / section_idx） |
| `prepare_quiz_sources` | 两条路径合成一条：选点 → 从证据表取块 → 出题 |
| 删 `_plan_section_quotas` / `_plan_quizzes_by_section` / `_plan_quiz_sources` | 被选点取代 |
| 删 `_support_evidence` | 改成按 `knowledge_point_evidence.chunk_id` 取块 |
| 删 `_weak_sections` / `_qualifies_as_weak` / `_section_usage` | 节不再是单位 |
| `MAX_QUIZZES_PER_SECTION` | 改语义：从「硬上限」变成「免费额度 2」 |
| `MAX_QUIZZES_PER_POINT` | **删**（被 0.25 缩水取代） |

### 5.1 顺带还掉的欠账

`_support_evidence(point, chunks)` 只在传进来的 chunks 里找，无节路径下只有抽样的 5 段 → 大部分点拿不到原文。

```sql
SELECT c.id, c.content, c.page_number, c.section_idx, c.heading_path
  FROM knowledge_point_evidence e
  JOIN chunks c ON c.id = e.chunk_id
 WHERE e.point_id = ANY(:point_ids)
 ORDER BY e.point_id, c.chunk_index, c.id
```

同时**过滤掉没有证据的点**——防中间态（删课件后 chunks 级联删、点表行的 GC 只在提炼时跑，可能滞后），正常库里一个都不会删。

---

## 6. 验收

### 6.1 纯函数（不碰 LLM / DB）

| # | 用例 | 断言 |
|---|---|---|
| 1 | 数量 | 20 个点、无历史、`M=5` → 恰好 5 个点 |
| 2 | **本套不重复（倾向）** | 分数接近时（全 0.5、20 点、`M=5`）→ 5 个点互不相同 |
| 3 | **刚考过必排最后** | 某点 `weak=0.8`、上一套刚考过 → 与所有"从未考过"（0.5）的点比较时排在其后 |
| 4 | **上两套可以反超** | 某点 `weak=0.8`、上两套考过（`0.8×0.65=0.52`）→ 排在从未考过（0.5）之前 |
| 5 | 补弱 | A、B 都从未考过；A 最近 3 次错 3（0.8）、B 错 1（0.4）；`M=1` → 返回 A |
| 6 | 覆盖 | A 曝光 0 次、B 曝光 10 次，weak 相同 → `M=1` 返回 A |
| 7 | **`M > N`** | 10 个点、`M=20` → 返回 20 个（有重复），每点 ≈2 次，不抛异常 |
| 8 | **`N = 1`** | 1 个点、`M=5` → 返回 5 个（全是它） |
| 9 | **`F > M`** | 6 份文件、5 题 → 覆盖 5 份不同文件，不抛异常 |
| 10 | **每节软上限** | 所有点在同一节、`M=5` → 前 2 题正常，第 3 题起分数被压，但**仍能出满 5 题** |
| 11 | **全部已掌握** | 所有点 `weak=0.2` → 不崩，按 exposure/decay 轮转 |
| 12 | **分数恒正** | 任意输入下 `score > 0`（保证候选永不为空） |
| 13 | **`weak` 严格小于 1** | `compute_weak(n=1000, wrong=1000) < 1.0` |
| 14 | 确定性 | 相同 `(输入, seed)` 两次输出相同；不同 seed 允许不同 |

> **#2 的措辞**：v4 没有"每点最多 1 题"的硬保证，所以断言写成「分数接近时互不相同」（倾向），**不能**写成「永远恰好每点 1 题」。

### 6.2 集成（碰库）

| # | 用例 | 断言 |
|---|---|---|
| 15 | 证据从表取 | 出了题的点，其 evidence 来自 `knowledge_point_evidence.chunk_id` |
| 16 | 无证据的点被排除 | 证据被删（点表行还在）的点不出现在候选里 |
| 17 | 老数据不炸 | `point_id` 为 NULL 的历史行存在时，选点照常返回 |

---

## 7. 风险

| 风险 | 处置 |
|---|---|
| **坏题正反馈** | 有歧义/答案错的题一直被抽、一直错、`weak` 一直高。LLM 现生成的题比 Anki 更可能出坏题。**本单最硬的洞，不修**（见 §7.1） |
| **重测弱项被推迟** | 一个连用 3 次的弱项 = `0.8×0.5×0.625 = 0.25 < 0.5` → 被压到"冷点补完才回来"。这是"覆盖优先"的代价，`β` 是这个权衡的旋钮 |
| 参数多半无依据 | 只有 `α`、`decay(1)`、点内 `0.25` 有推导；其余标「暂定」 |
| **软重复** | 候选里所有点都在最近两套出现过时，最弱的会连续出现。这是"没别的可考了"的正确退化；UI 不承诺「绝不重复」 |
| 老数据 `point_id` 为 NULL | 接受未测过渡期，不回填 |
| 派生 SQL 变慢 | 两条触发条件同时成立再建缓存表 |
| 已掌握的点基本不回来 | **接受**。要补只能给 weak 加时间衰减，**不是**改 `used_count`（方向反了） |
| **`α` 被误降到 0** | 会同时破坏「刚考过排最后」和「分数恒正」两条保证。写成常量 + 一条单测钉住 |

### 7.1 坏题为什么不在本单修

想加「同一道题连续判错 ≥3 次就不再考」——**不采用**：

```
① 单位错了：坏的是「题」，不是「点」
   按点拉黑会把一个真难、确实不会的点永久放弃 → 把"补弱"废掉
② 题没有稳定身份：每次现生成，无法按题拉黑
```

正确做法是**用户侧报告入口**（人标记坏题），要给 `quizzes` 加一列（迁移 030），本单承诺不新增迁移，**排下一单**。

---

## 8. 现在不该做的

1. **任何需要拟合参数的模型**：FSRS / BKT / IRT。升级条件：单用户单笔记本有效作答 ≥ 500 条 **且** 题目有稳定身份。
2. **任何硬性拦截**——包括"每点最多 1 题""每节最多 2 题""每文件至少 1 题"。它们都已经变成乘性因子；不要因为"看起来更好控制"再加回来。
3. **建缓存表**。等规模触发。
4. **间隔重复**（due date）。需要「每天来一次」的使用事实。
5. **坏题拉黑**（要迁移，见 §7.1）。
6. **衰减函数改成指数形式**。三档查表更好测。

---

## 9. 界面

- 知识点 tab 每行加「状态」：未测 / 薄弱 / 已掌握（与后端口径一致，不另算）
- 出题弹框不暴露 `α` / `K` / `decay` / `β` / `k`
- 卡片详情不解释「为什么选了这个点」
