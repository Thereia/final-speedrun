# Q3 施工单：按知识点选点（补弱 + 覆盖 + 随机）v2

> 2026-11-28。**不新增迁移、不建新表。** 上游：S5 已合并。
> 算法经 `astra-cases` 两轮定稿：v1 给骨架，v2 把我改的四处逐条裁决（三处守我、一处守它）。
> 机制依据见 `docs/research/research-practice-selection.md`。

---

## 0. 一句话

**选点单位从「节」换成「知识点」**：状态全部从现有表派生，用「平滑错误率 + 冷却 + 最少使用 + randomesque」四件事同时满足补弱、覆盖、不重样。

### 0.1 为什么不再用节当单位

「节」是分析用的坐标，不是学习用的单位。同一节里 4 个知识点，考哪一个对用户是不同的事。节只保留一个作用：装配时的上限（同节最多 2 题，防近义题）。

### 0.2 依据分档（写文档只能用这一档的措辞）

| 部分 | 依据 |
|---|---|
| 冷却 / 曝光控制 | CAT 的 exposure control（Sympson-Hetter 一类），**退化版** |
| 每节 ≤2、每文件 ≥1 | CAT 的内容平衡（蓝本约束），**退化版** |
| 用「平滑错误率」当薄弱信号 | **无对应物**。CAT 用 IRT 能力估计 θ̂；我们的题现生成、没有校准难度 |
| 参数（K=3、α=1、k=2、C=2） | **暂定，无依据** |
| 不拟合 FSRS / BKT / IRT | 明确不做：题无稳定身份、历史近 0 |

---

## 1. 算法

```
select_points(notebook_id, user_id, m, set_no) -> list[point]

① 派生状态：一条 SQL，每点一行
   { point_id, wrong, n, last_used_set_index, used_count }
   weak = (wrong + ALPHA) / (n + 2*ALPHA)        # Laplace 平滑，见 §1.2

② 冷却硬排除
   eligible = { p | last_used_set_index == 0  or  last_used_set_index > C }
   while len(eligible) < m and C' >= 0:          # 候选不够逐级放宽
       C' -= 1
       eligible = 放宽后集合

③ 排序
   for p in eligible:
       w = weak(p)                               # 已掌握的点置 0
       if n(p) >= N_MASTER and w <= E_MASTER:
           w = 0.0
       rank[p] = ( w desc,                       # 1) 弱项在前
                   used_count asc,               # 2) 曝光少的在前（覆盖）
                   last_used_set_index desc,     # 3) 隔越久越前
                   jitter(seed, p) )             # 4) 平局随机

④ randomesque
   ordered = sort(eligible, by rank)
   pool    = ordered[0 : k*m]
   chosen  = sample_without_replacement(pool, m, seed)

⑤ 装配（约束放宽顺序见 §1.3）
   每文件 ≥1（硬，前提 F <= m）
   每节 ≤2（soft，仅允许放宽一次到 3）
```

### 1.1 一条必须写进代码注释的边界

```
"两次不重样"的硬保证只在 N >= 2M 时成立
N = 点数，M = 本套题量
```

`N < 2M` 时自动放宽冷却。物理上做不到零重复，UI 不许承诺。

### 1.2 `weak` 用 Laplace 平滑，不做「未知 = 0.5」特判

```
weak = (wrong + α) / (n + 2α)，α = 1

n=0         → 0.50   未知，自然等于原来那个特判值
n=1 全错    → 0.67   不再是 1.0，不登顶（这是"一次手滑推到头部"的解药）
n=1 全对    → 0.33
n=3 错 2    → 0.60
```

**一个公式同时解决三件事**：未知点的初值、样本少时的手滑尖峰、避免额外的 `n >= 2` 门槛。

两个旋钮分工明确：`K` 管「看多近」（窗口 = 该点最近 K 次被考），`α` 管「证据多薄」（越大越钝，α=2 时 1/1 → 0.6）。

### 1.3 装配的约束与放宽顺序

```
硬：每文件 ≥1 题          前提 F <= m（F = 勾选文件数）
    F > m 时退化为「最大化覆盖文件数」——6 份文件 5 题时「每份 1 题」数学上无解
硬：每节 ≤2 题（仅允许放宽一步到 3）
soft：出不满时按顺序放宽
      ① 冷却 C-1（用户看不见）
      ② 每节 2→3（半可见，且只允许这一步）
      ③ 放弃某份文件（违约，最后手段）
```

**「题全挤两节」的风险被 `每文件 ≥1` 对冲**：硬约束会强制把题铺到多份文件上，而文件通常跨节，所以只在 `F` 很小的退化场景出现（那时也没几节可挤）。

每节上限**只放宽一次**：一旦允许 3→4→…，才会真的挤出「两节装下整卷」。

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
         MIN(so.set_index) AS last_used_set_index,
         COUNT(*)          AS used_count
    FROM quiz_set_knowledge_points k
    JOIN sets_ordered so ON so.id = k.set_id
   WHERE k.point_id IS NOT NULL
   GROUP BY k.point_id
)
SELECT nkp.id                             AS point_id,
       COALESCE(r.wrong, 0)               AS wrong,
       COALESCE(r.n, 0)                   AS n,
       COALESCE(u.last_used_set_index, 0) AS last_used_set_index,
       COALESCE(u.used_count, 0)          AS used_count
  FROM notebook_knowledge_points nkp
  LEFT JOIN recent r ON r.point_id = nkp.id
  LEFT JOIN used   u ON u.point_id = nkp.id
 WHERE nkp.notebook_id = :nid
```

**`weak` 在 Python 里算**（`(wrong + α) / (n + 2α)`），SQL 只出原始计数——这样 α 改了不用改 SQL，也方便单测。

三条 v1 的错已修：`quiz_set_knowledge_points.set_id`（不是 `quiz_set_id`）、`notebook_knowledge_points.id`（不是 `point_id`）、`quizzes.set_id`。
两条补的口径：`h.notebook_id = :nid`（防跨笔记本串）、`h.judge_status = 'done'`（未判的 `is_correct` 是 NULL，算进来会被当答错）。

### 2.2 不存表的两个代价

**① P1 之前的老行**（`quiz_set_knowledge_points.point_id` 为 NULL）进不了 per-point 统计。**接受**，不回填——读侧按名字匹配会造出第二个真相源，静默错归属比一段未测过渡期更贵。

**② 规模上去会慢**：单笔记本点数 > 500 **或** 单用户历史 > 10 万行，同时成立才建缓存表。现在不建。

---

## 3. 参数

| 参数 | 值 | 来源 |
|---|---|---|
| `K` 窗口 | **3** | **暂定，无依据**。窗口按「该点最近 K 次被考」；每套最多 1 题，K 太大会变成「全部历史」 |
| `ALPHA` 平滑 | **1** | **暂定，无依据**。见 §1.2 四个值 |
| `k` randomesque | **2** | **暂定，无依据**。从 top 2m 抽 m |
| `C` 冷却期 | **2** | **暂定，无依据** |
| `N_MASTER` / `E_MASTER` | **4** / **0.25** | **暂定，无依据**。上线前几乎不触发 |
| seed | `hash(user_id, notebook_id, set_no)` | 同输入可复现（单测靠它），不同套不同 |

**六个参数没有一个有实验依据。** 文档里不许写成「根据经验」。

---

## 4. 冷启动的实际行为

历史为空时：

```
所有 weak = 0.5（Laplace 自然得出）
无人触达掌握
排序只剩 used_count(全0) → last_used(全0) → jitter
```

```
第一套 = 随机 m 个点
第二套起 = 冷却排除刚用过的 + used_count 把没出现过的顶上来
        = 最少使用优先的轮转 + 随机平局
```

**不需要为冷启动写单独分支。** 这个退化行为正确。

### 4.1 「连续生成不答题会重复」不是缺陷，是无信号时的正确行为

```
无作答 → 退化为覆盖轮转
冷却保证相邻 C 套不重叠
used_count ASC 保证先刷从未考过的点
→ 先刷满 ceil(N/m) 套、每个点至少出现一次，才开始第二轮
```

第二轮重复是「点数有限」的必然，也是覆盖该有的样子。

---

## 5. 要改的代码点

| 位置 | 改什么 |
|---|---|
| 新模块 `services/point_selection.py` | 纯函数：`compute_weak`、`rank_points`、`randomesque`、`assemble`、`select_points`。不碰 DB |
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

改：

```sql
SELECT c.id, c.content, c.page_number, c.section_idx, c.heading_path
  FROM knowledge_point_evidence e
  JOIN chunks c ON c.id = e.chunk_id
 WHERE e.point_id = ANY(:point_ids)
 ORDER BY e.point_id, c.chunk_index, c.id
```

还要**过滤掉没有证据的点**（文件删了证据会跟着走，点表行可能还在）。

---

## 6. 验收

### 6.1 纯函数（不碰 LLM / DB）

| # | 用例 | 断言 |
|---|---|---|
| 1 | 数量 | 20 个点、无历史、`m=5` → 恰好 5 个互不相同的点 |
| 2 | 不重样 | N=20、m=5、C=2，前两套各 5 个互异 → 第三套与前两套无交集 |
| 3 | 补弱 | A、B 不在冷却、曝光相同；A 最近 3 次错 3、B 错 1；`m=1` → 返回 A |
| 4 | **平滑防手滑** | 只考过 1 次且错（`n=1, wrong=1`）vs 考过 4 次错 3（`n=4, wrong=3`）→ **返回后者**（0.60 > 0.67 是错的，见下注） |
| 5 | 覆盖 tiebreak | A、B 都无作答；A 曝光 3、B 曝光 0；`m=1` → 返回 B |
| 6 | 掌握压底 | M（n=4、错 1，已掌握）与 U（无作答）在池里；`m=1` → 返回 U |
| 7 | 冷启动覆盖 | N=7、m=5、C=2、历史全空；连跑 2 套，两套并集 = 全部 7 个点 |
| 8 | 冷却不足放宽 | N=5、m=5、C=2，上一套用了全部 5 个 → 仍返回 5 个点 |
| 9 | **文件数 > 题量** | F=6、m=5 → 返回 5 个点、覆盖 5 份不同文件（不抛异常、不死循环） |
| 10 | **每节只放宽一步** | 所有候选集中在 2 节、`m` 大于 `2×2` → 最多把节上限放到 3，不无限放宽 |
| 11 | 确定性 | 相同 `(输入, seed)` 两次输出相同；不同 seed 允许不同 |

> **#4 的注**：Laplace 下 `n=1,wrong=1` → 0.67；`n=4,wrong=3` → 0.60。所以「考过 4 次错 3」的 weak **更低**，按排序它会排在后面。这条要断言的是**不会因为一次错就登顶**（`n=1` 的 0.67 < 1.0），而不是"错 3 次更该考"。断言写法：`compute_weak(1,1) < 1.0` 且 `compute_weak(1,1) - compute_weak(4,3) < 0.1`（两者接近，不会拉开一个身位）。

### 6.2 集成（碰库）

| # | 用例 | 断言 |
|---|---|---|
| 12 | 证据从表取 | 出了题的点，其 evidence 来自 `knowledge_point_evidence.chunk_id`，不是同节随机块 |
| 13 | 无证据的点被排除 | 证据被删（点表行还在）的点不出现在候选里 |
| 14 | 老数据不炸 | `point_id` 为 NULL 的历史行存在时，选点照常返回 |

---

## 7. 风险

| 风险 | 处置 |
|---|---|
| **坏题正反馈** | 一道有歧义/答案错的题 → 一直被抽 → 一直错 → `weak` 一直高。**LLM 现生成的题比 Anki 更可能出坏题**。这是本单最该警惕的洞 |
| 参数全无依据 | 六个都标「暂定」；上线看数据再调。不许写「根据经验」 |
| `N < 2M` 必然重复 | 代码自动放宽；UI 不承诺 |
| 老数据 `point_id` 为 NULL | 接受未测过渡期，不回填 |
| 派生 SQL 变慢 | 两条触发条件同时成立再建缓存表 |
| 已掌握的点基本不回来 | **接受**。没有时间衰减就没有"该复习了"这个概念。将来要补，唯一正确的旋钮是给 mastered 加时间衰减（FSRS 退化版），**不是**改 `used_count` |

### 7.1 坏题为什么不在本单修

想加"同一道题连续判错 ≥3 次就不再考"——**不采用**：

```
① 单位错了：坏的是「题」，不是「点」
   按点拉黑会把一个真难、确实不会的点永久放弃 → 把"补弱"这个目标本身废掉
② 题没有稳定身份：每次现生成，无法按题拉黑
```

正确做法是**用户侧报告入口**（人来标记坏题），而不是算法偷偷放弃一个点。但那需要给 `quizzes` 加一列（迁移 030），本单承诺不新增迁移，所以**排下一单**。

---

## 8. 现在不该做的

1. **任何需要拟合参数的模型**：FSRS 17 参数、BKT 4 参数、IRT 的 a/b/c。升级条件：单用户单笔记本有效作答 ≥ 500 条 **且** 题目有稳定身份。
2. **每文件 ≥1 的硬约束求解器**（带约束装箱）。现在用「`F <= m` 时硬、`F > m` 时最大化覆盖」的分段规则。
3. **建缓存表**。等规模触发。
4. **间隔重复**（due date）。需要「每天来一次」的使用事实。
5. **坏题拉黑**（要迁移，见 §7.1）。

---

## 9. 界面

- 知识点 tab 每行加「状态」：未测 / 薄弱 / 已掌握（与后端口径一致，不另算）
- 出题弹框不暴露 `K` / `α` / `C` / `k`
- 卡片详情不解释「为什么选了这个点」
