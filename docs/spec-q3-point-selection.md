# Q3 施工单：按知识点选点（补弱 + 覆盖 + 随机）v3

> 2026-11-28。**不新增迁移、不建新表。** 上游：S5 已合并。
> v3 把「冷却硬排除」换成「按套龄衰减」：砍掉 3 层、修掉「窗口跨越 6–9 套」的 bug。
> 机制依据见 `docs/research/research-practice-selection.md`；算法经 `astra-cases` 三轮裁决。

---

## 0. 一句话

**选点单位从「节」换成「知识点」**：状态全部从现有表派生，用「平滑错误率 × 套龄衰减 + 最少使用 + randomesque」同时满足补弱、覆盖、不重样。

### 0.1 为什么不用节当单位

「节」是分析用的坐标，不是学习用的单位。同一节里 4 个知识点，考哪一个对用户是不同的事。节只保留一个作用：装配时**每节最多 2 题**，防近义题挤在一起。

### 0.2 v3 换了什么

| | v2 | v3 |
|---|---|---|
| 不重样 | **硬排除**：最近 C=2 套出现过的点不许入选 | **软衰减**：按套龄乘 0.5 / 0.65 / 1.0 |
| 层数 | 10 | **7** |
| `C` 参数 | 有 | **删** |
| 「候选不够就放宽」 | 有 | **删**（权重法不会清空候选） |
| 窗口 `K=3` 的实际跨度 | 6–9 套（被冷却撑大） | **就是最近 3 套** |

### 0.3 依据分档

| 部分 | 依据 |
|---|---|
| 按套龄衰减 + 内容平衡 | CAT 的 exposure control / content balancing，**退化版** |
| `decay(1) = 0.5` | **有推导**：见 §1.2，它是保住「刚考过排最后」的唯一最大值 |
| `decay(2) = 0.65` | **暂定**（有上界约束，见 §1.2） |
| `K=3`、`ALPHA=1`、`k=2` | **暂定，无依据** |
| 用「平滑错误率」当薄弱信号 | **无对应物**。CAT 用 IRT 能力估计 θ̂；我们的题现生成、没有校准难度 |
| 不拟合 FSRS / BKT / IRT | 明确不做：题无稳定身份、历史近 0 |

---

## 1. 算法

```
select_points(notebook_id, user_id, m, set_no) -> list[point]

① 派生状态：一条 SQL，每点一行
   { point_id, wrong, n, sets_since_last_use, used_count }

② 算 weak（Laplace 平滑，见 §1.1）
   weak = (wrong + ALPHA) / (n + 2*ALPHA)

③ 已掌握压底
   if n >= N_MASTER and weak <= E_MASTER:  weak = 0.0

④ 算 score（按套龄衰减，见 §1.2）
   score = weak × decay(sets_since_last_use)

⑤ 排序
   ( score desc,          # 1) 补弱 + 低频优先合成一个数
     used_count asc,      # 2) 同等分数时，曝光少的先（覆盖）
     jitter(seed, p) )    # 3) 平局随机

⑥ randomesque
   pool   = ordered[0 : k*m]
   chosen = sample_without_replacement(pool, m, seed)

⑦ 装配（见 §1.3）
```

### 1.1 `weak` 用 Laplace 平滑，不做「未知 = 0.5」特判

```
weak = (wrong + 1) / (n + 2)

n=0         → 0.50   未知，公式自然给出
n=1 全错    → 0.67   不再是 1.0，不登顶（"一次手滑"的解药）
n=1 全对    → 0.33
n=3 错 2    → 0.60
```

**一个公式解决三件事**：未知初值、样本少时的手滑尖峰、避免额外的 `n >= 2` 门槛。

**关键性质**：`ALPHA > 0` 时 `weak` **严格小于 1**（错全了也只是 `(n+1)/(n+2)`）。§1.2 的保证依赖这一条。

### 1.2 套龄衰减：`0.5 / 0.65 / 1.0`

```
sets_since_last_use：这个点上一次出现在第几套之前（0 = 从未出现）
  0（上一套出现过）  → × 0.50
  1（上两套出现过）  → × 0.65
  ≥2 或从未出现过    → × 1.00
```

**为什么 `decay(1)` 必须 ≤ 0.5**：

```
要保证「刚考过的点排在所有从未考过的点之后」：
    decay(1) × max(weak)  <  weak_never
    decay(1) × (趋近 1)   <  0.5
⟹  decay(1) ≤ 0.5，取等号 0.5
```

`weak` 严格小于 1，所以 `0.5 × weak` **严格小于 0.5** —— 不是平局，是必然排后。**这个 0.5 是推出来的，不是拍的。**

**为什么 `decay(2) = 0.65` 而不是 0.8**：

```
0.8 会让「上两套 + weak=0.9」得到 0.72 > 0.5
→ 直接跳过从未考过的点
→ 与「提高低频考点权重」的意图相反
0.65 要求 weak > 0.77 才能反超，门槛合理
```

**为什么用三档查表而不是指数函数**：

套数是离散小整数（0 / 1 / ≥2），指数只有三个点有意义；`1 − e^(−k·t)` 永远到不了 1，还得再 clamp 一段，等于绕一圈回到查表，还多一个说不清的 `k`。三行查表更好测、更好断言。

**护栏：`ALPHA` 不许降到 0。** `0.5` 的保证依赖 `weak < 1`；`ALPHA = 0` 时 weak 能取到 1.0，就退化成"刚考过 = 从未考过"，那时才需要靠 `used_count` 兜底。

### 1.3 装配的约束与放宽顺序

```
硬：每文件 ≥1 题          前提 F <= m（F = 勾选文件数）
    F > m 时退化为「最大化覆盖文件数」——6 份文件 5 题时数学上无解
硬：每节 ≤2 题（仅允许放宽一步到 3）
soft：出不满时按顺序放宽
      ① 每节 2→3（半可见，只允许这一步）
      ② 放弃某份文件（违约，最后手段）
```

**v3 少了「先放宽冷却」这一步**——没有硬排除，就不会因为排除而凑不满。

### 1.4 Q1 三条约束怎么改

| Q1 约束 | 改成 |
|---|---|
| 每点每套最多 2 题 | **1**（一点一题） |
| 每节最多 2 题 | 保留（装配上限，仅放宽到 3） |
| 每文件至少 1 题 | 保留为硬，**加前提 `F <= m`** |

---

## 2. 状态：不建表，全部派生

源日志（`user_quiz_history` + `quizzes.knowledge_point_id`）可全量重放，24~52 点、历史近 0 的规模下建缓存表是负收益。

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
         -- 0 = 从未出现；1 = 上一套出现过；2 = 上两套；以此类推
         COALESCE(MIN(so.set_index), 0) AS sets_since_last_use,
         COUNT(*) AS used_count
    FROM quiz_set_knowledge_points k
    JOIN sets_ordered so ON so.id = k.set_id
   WHERE k.point_id IS NOT NULL
   GROUP BY k.point_id
)
SELECT nkp.id                             AS point_id,
       COALESCE(r.wrong, 0)               AS wrong,
       COALESCE(r.n, 0)                   AS n,
       COALESCE(u.sets_since_last_use, 0) AS sets_since_last_use,
       COALESCE(u.used_count, 0)          AS used_count
  FROM notebook_knowledge_points nkp
  LEFT JOIN recent r ON r.point_id = nkp.id
  LEFT JOIN used   u ON u.point_id = nkp.id
 WHERE nkp.notebook_id = :nid
```

`weak`、`score`、排序都在 Python 里算——参数改了不用改 SQL，也方便单测。

三条列名已修：`quiz_set_knowledge_points.set_id`、`notebook_knowledge_points.id`、`quizzes.set_id`。
两条口径已补：`h.notebook_id = :nid`（防跨笔记本串）、`h.judge_status = 'done'`（未判的 `is_correct` 是 NULL，算进来会被当答错）。

### 2.2 不存表的两个代价

**① P1 之前的老行**（`quiz_set_knowledge_points.point_id` 为 NULL）进不了 per-point 统计。**接受**，不回填——读侧按名字匹配会造出第二个真相源。

**② 规模上去会慢**：单笔记本点数 > 500 **或** 单用户历史 > 10 万行，同时成立才建缓存表。

---

## 3. 参数

| 参数 | 值 | 来源 |
|---|---|---|
| `K` 窗口 | **3** | **暂定**。窗口按「该点最近 K 次被考」；每套最多 1 题，K 大会变成「全部历史」 |
| `ALPHA` 平滑 | **1** | **暂定**。取值影响 §1.2 的保证，**不许降到 0** |
| `decay(1)` | **0.5** | **有推导**：保住「刚考过排最后」的唯一最大值 |
| `decay(2)` | **0.65** | **暂定**（有上界，0.8 会让弱项反超未考过的） |
| `k` randomesque | **2** | **暂定** |
| `N_MASTER` / `E_MASTER` | **4** / **0.25** | **暂定**，上线前几乎不触发 |
| seed | `hash(user_id, notebook_id, set_no)` | 同输入可复现，不同套不同 |

**除 `decay(1)=0.5` 外，其余都无实验依据。** 文档里不许写成「根据经验」。

---

## 4. 冷启动与无信号时

### 4.1 历史为空

```
所有 weak = 0.5，无人已掌握
score = 0.5 × 1.0（从未出现）= 0.5，全部打平
排序只剩 used_count(全0) → jitter
```

```
第 1 套 = 随机 m 个
第 2 套起 = 上一套的 ×0.5 掉到 0.25（严格低于 0.5）
        = 自动排到所有没考过的点后面
```

**不需要为冷启动写分支。**

### 4.2 连续生成不答题

```
无作答 → weak 全是 0.5（或上一套的 0.25）
decay 把刚考过的压到所有没考过的后面
→ 先刷满 ceil(N/m) 套、每个点至少出现一次，才开始第二轮
```

这不是缺陷，是覆盖该有的样子。

---

## 5. 要改的代码点

| 位置 | 改什么 |
|---|---|
| 新模块 `services/point_selection.py` | 纯函数：`compute_weak`、`decay`、`compute_score`、`rank_points`、`randomesque`、`assemble`、`select_points`。不碰 DB |
| `quiz_generation_service.py` 新增 `_select_points_sql` | §2.1 那条 SQL |
| `prepare_quiz_sources` | 两条路径合成一条：选点 → 从证据表取块 → 出题 |
| 删 `_plan_section_quotas` / `_plan_quizzes_by_section` / `_plan_quiz_sources` | 被选点取代 |
| 删 `_support_evidence` | 改成按 `knowledge_point_evidence.chunk_id` 取块 |
| 删 `_weak_sections` / `_qualifies_as_weak` / `_section_usage` | 节不再是单位 |
| `MAX_QUIZZES_PER_SECTION` | 保留（装配上限） |
| `MAX_QUIZZES_PER_POINT` | 2 → 1 |
| `_render_topic_hint` 的「第 N 页」分支 | 改「第 N 题」或章节名 |

### 5.1 顺带还掉的欠账

`_support_evidence(point, chunks)` 只在传进来的 chunks 里找，无节路径下只有抽样的 5 段 → 大部分点拿不到原文。

```sql
SELECT c.id, c.content, c.page_number, c.section_idx, c.heading_path
  FROM knowledge_point_evidence e
  JOIN chunks c ON c.id = e.chunk_id
 WHERE e.point_id = ANY(:point_ids)
 ORDER BY e.point_id, c.chunk_index, c.id
```

另外要**过滤掉没有证据的点**——它是防中间态的兜底（删课件后 `chunks` 级联删、点表行的 GC 只在提炼时跑，可能滞后），正常库里一个都不会删。

---

## 6. 验收

### 6.1 纯函数（不碰 LLM / DB）

| # | 用例 | 断言 |
|---|---|---|
| 1 | 数量 | 20 个点、无历史、`m=5` → 恰好 5 个互不相同的点 |
| 2 | **刚考过必排最后** | 某点 `weak=0.99`、上一套刚考过（`score = 0.495`）→ 排在所有 `weak=0.5` 的未考点之后 |
| 3 | **上两套可以反超** | 某点 `weak=0.9`、上两套考过（`score=0.585`）→ 排在未考点（0.5）之前 |
| 4 | 补弱 | A、B 都是从未考过；A 最近 3 次错 3、B 错 1；`m=1` → 返回 A |
| 5 | 覆盖 tiebreak | A、B 都无作答、都从未考过；A 曝光 3、B 曝光 0；`m=1` → 返回 B |
| 6 | 掌握压底 | M（n=4、错 1，已掌握，score=0）与 U（无作答，0.5）在池里；`m=1` → 返回 U |
| 7 | 冷启动覆盖 | N=7、m=5、历史全空；连跑 2 套，两套并集 = 全部 7 个点 |
| 8 | **全都在最近两套里** | N=5、m=5，全部点上一套都用过 → 仍返回 5 个点（不抛异常、不饿死） |
| 9 | **文件数 > 题量** | F=6、m=5 → 返回 5 个点、覆盖 5 份不同文件 |
| 10 | **每节只放宽一步** | 所有候选集中在 2 节、`m` 大于 `2×2` → 节上限最多到 3 |
| 11 | 确定性 | 相同 `(输入, seed)` 两次输出相同；不同 seed 允许不同 |
| 12 | **`weak` 严格小于 1** | `compute_weak(n=1000, wrong=1000) < 1.0`（§1.2 的保证依赖它） |

### 6.2 集成（碰库）

| # | 用例 | 断言 |
|---|---|---|
| 13 | 证据从表取 | 出了题的点，其 evidence 来自 `knowledge_point_evidence.chunk_id` |
| 14 | 无证据的点被排除 | 证据被删（点表行还在）的点不出现在候选里 |
| 15 | 老数据不炸 | `point_id` 为 NULL 的历史行存在时，选点照常返回 |

---

## 7. 风险

| 风险 | 处置 |
|---|---|
| **坏题正反馈** | 有歧义/答案错的题一直被抽、一直错、`weak` 一直高。LLM 现生成的题比 Anki 更可能出坏题。**这是本单最硬的洞** |
| 参数多半无依据 | 只有 `decay(1)=0.5` 有推导；其余标「暂定」，上线看数据再调 |
| **软重复** | 候选里所有点都在最近两套出现过时，最弱的会连续出现。这是「没别的可考了」的正确退化，不是缺陷；UI 不承诺「绝不重复」 |
| 老数据 `point_id` 为 NULL | 接受未测过渡期，不回填 |
| 派生 SQL 变慢 | 两条触发条件同时成立再建缓存表 |
| 已掌握的点基本不回来 | **接受**。要补只能给 mastered 加时间衰减，**不是**改 `used_count`（方向是反的：越弱的点曝光越多，会被它惩罚） |

### 7.1 坏题为什么不在本单修

想加「同一道题连续判错 ≥3 次就不再考」——**不采用**：

```
① 单位错了：坏的是「题」，不是「点」
   按点拉黑会把一个真难、确实不会的点永久放弃 → 把"补弱"废掉
② 题没有稳定身份：每次现生成，无法按题拉黑
```

正确做法是**用户侧报告入口**（人来标记坏题），需要给 `quizzes` 加一列（迁移 030），本单承诺不新增迁移，**排下一单**。

---

## 8. 现在不该做的

1. **任何需要拟合参数的模型**：FSRS / BKT / IRT。升级条件：单用户单笔记本有效作答 ≥ 500 条 **且** 题目有稳定身份。
2. **每文件 ≥1 的硬约束求解器**（带约束装箱）。用「`F <= m` 时硬、`F > m` 时最大化覆盖」的分段规则。
3. **建缓存表**。等规模触发。
4. **间隔重复**（due date）。需要「每天来一次」的使用事实。
5. **坏题拉黑**（要迁移，见 §7.1）。
6. **衰减函数改成指数形式**。三档查表更好测，指数多一个说不清的参数。

---

## 9. 界面

- 知识点 tab 每行加「状态」：未测 / 薄弱 / 已掌握（与后端口径一致，不另算）
- 出题弹框不暴露 `K` / `α` / `decay` / `k`
- 卡片详情不解释「为什么选了这个点」
