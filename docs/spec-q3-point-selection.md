# Q3 施工单：按知识点选点（补弱 + 覆盖 + 随机）

> 2026-11-28。**不新增迁移、不建新表。** 上游：S5 已合并（出题只剩课件一条路，试卷只做参考题）。
> 算法由 `astra-cases` 定稿，依据是 `docs/research/research-practice-selection.md` 的工程机制调研。

---

## 0. 一句话

**选点单位从「节」换成「知识点」**：全部状态从现有表派生，用「滚动错误率 + 冷却期 + 最少使用 + 随机取样」四件事同时满足补弱、覆盖、不重样。

### 0.1 为什么不再用节当单位

「节」是分析需要的坐标，不是学习需要的单位。同一节里 4 个知识点，考哪一个对用户是不同的事。

节只保留一个作用：**装配时的上限**（同节最多 2 题，防近义题挤在一起）。

### 0.2 依据分档（写文档时只能用这一档的措辞）

| 部分 | 依据 |
|---|---|
| 冷却 / 曝光控制 | **CAT 的 exposure control**（Sympson-Hetter 一类），可照搬退化版 |
| 每节 ≤2、每文件 ≥1 | **CAT 的内容平衡（蓝本约束）**，可照搬 |
| 用「最近 K 次错误率」当薄弱信号 | **没有对应物**。CAT 用能力估计 θ̂，我们用错误率，因为题目是 LLM 现生成的、没有校准难度 |
| 具体参数（K=10、k=2、C=2） | **暂定，无依据**。上线后再看 |
| 不拟合 FSRS / BKT / IRT | **明确不做**。题没有稳定身份、历史近 0，拟合出来的参数没有意义 |

---

## 1. 算法

```
select_points(notebook_id, user_id, m, set_no) -> list[point]

① 派生状态：一条 SQL，每点一行
   { point_id, weak(0..1), recent_attempts, last_used_set_index, used_count }

② 冷却硬排除（同时服务"不重样"与"轮转覆盖"）
   eligible = { p | last_used_set_index == 0  or  last_used_set_index > C }
   C' = C
   while len(eligible) < m and C' >= 0:     # 点数不够就逐级放宽
       C' -= 1
       eligible = { p | last_used_set_index == 0 or last_used_set_index > C' }

③ 打分
   for p in eligible:
       w = weak(p)                          # 未知 = 0.5
       if recent_attempts(p) >= N_MASTER and weak(p) <= E_MASTER:
           w = 0.0                          # 已掌握压底
       rank[p] = ( w desc,                  # 1) 弱项在前
                   used_count asc,          # 2) 曝光少的在前（覆盖）
                   last_used_set_index desc,# 3) 隔越久越前
                   jitter(seed, p) )        # 4) 平局随机

④ randomesque
   ordered = sort(eligible, by rank)
   pool    = ordered[0 : k*m]
   chosen  = sample_without_replacement(pool, m, seed)

⑤ 装配
   按 chosen 顺序取，同节最多 2 题（硬）
   m 足够时，补齐还没出过题的文件（soft）
```

### 1.1 一条必须写进代码的边界

```
"两次不重样"的硬保证只在 N >= 2M 时成立
  N = 点数，M = 本套题量
```

`N < 2M` 时自动放宽冷却，用「最久未用优先」兜底。**物理上做不到零重复，别假装能做到。**

### 1.2 Q1 三条约束怎么改

| Q1 约束 | 改成 | 为什么 |
|---|---|---|
| 每点每套最多 2 题 | **1** | 按点出题后，一点一题；2 题上限无意义 |
| 每节最多 2 题 | **保留**（装配硬上限） | 防同节近义题 |
| 每文件至少 1 题 | **降为 soft** | 硬解是带约束的装箱问题；`m` 够时才补 |

---

## 2. 状态：不建表，全部派生

**结论：不存。** 源日志（`user_quiz_history` + `quizzes.knowledge_point_id`）是全量可重放的，在 24~52 点、历史近 0 的规模下建缓存表是负收益。

### 2.1 派生 SQL（v2 已核列名，v1 的三处写错已修）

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
         SUM(CASE WHEN NOT is_correct THEN 1 ELSE 0 END)::float / COUNT(*) AS weak,
         COUNT(*) AS recent_attempts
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
SELECT nkp.id                            AS point_id,
       COALESCE(r.weak, 0.5)             AS weak,
       COALESCE(r.recent_attempts, 0)    AS recent_attempts,
       COALESCE(u.last_used_set_index, 0) AS last_used_set_index,
       COALESCE(u.used_count, 0)         AS used_count
  FROM notebook_knowledge_points nkp
  LEFT JOIN recent r ON r.point_id = nkp.id
  LEFT JOIN used   u ON u.point_id = nkp.id
 WHERE nkp.notebook_id = :nid
```

**v1 的三处错**（已按 `storage/models.py` 核对）：

```
quiz_set_knowledge_points 的套卡外键叫 set_id，不是 quiz_set_id
notebook_knowledge_points 主键叫 id，不是 point_id
quizzes 的套卡外键叫 set_id，不是 quiz_set_id
```

另加两条 v1 没写的口径：`h.notebook_id = :nid`（防跨笔记本串）、`h.judge_status = 'done'`（未判的 `is_correct` 是 NULL，算进来会被当答错）。

### 2.2 不存表的两个代价（诚实写在这里）

**① P1 之前的老行 `quizzes.knowledge_point_id` 指向的 `quiz_set_knowledge_points.point_id` 是 NULL** → 这些历史进不了 per-point 统计。处理：**接受**，它们只进全局统计。不回填（读侧按名字匹配会造出第二个真相源，静默错归属比"一段未测过渡期"更贵）。

**② 规模上去会慢** → 单笔记本点数 > 500 **或** 单用户历史 > 10 万行，同时成立才建缓存表。现在不建。

---

## 3. 参数（每个都标来源）

| 参数 | 值 | 来源 |
|---|---|---|
| `K` 窗口 | **10** | **暂定，无依据**。工程直觉：≈半套到两套题量 |
| `k` randomesque | **2** | **暂定，无依据**。从 top 2m 里抽 m |
| `C` 冷却期 | **2** | **暂定，无依据**。"连续两套不重"再加一套缓冲 |
| `N_MASTER` | **4** | **暂定，无依据**。上线前几乎不会触发，占位 |
| `E_MASTER` | **0.25** | **暂定，无依据**。同上 |
| seed | `hash(user_id, notebook_id, set_no)` | 同输入可复现（单测得靠它），不同套自动不同 |

**这五个数没有一个有实验依据。** 施工单里必须原样标注，不许写成"根据经验"。

---

## 4. 冷启动的实际行为

历史为空时：

```
所有 weak = 0.5（未知）
没人触达"掌握"
排序只剩 used_count(全0) → last_used(全0) → jitter
```

所以：

```
第一套 = 随机 m 个点
第二套起 = 冷却排除刚用过的 + used_count 把没出现过的顶上来
        = 最少使用优先的轮转 + 随机平局
```

**不需要为冷启动写单独分支。** 这个退化行为本身是对的。

---

## 5. 要改的代码点

| 位置 | 改什么 |
|---|---|
| 新模块 `services/point_selection.py` | 纯函数 `select_points(points, stats, used_sets, m, K, k, C, seed)`，不碰 DB |
| `quiz_generation_service.py` 新增 `_select_points_sql` | §2.1 那条 SQL |
| `prepare_quiz_sources` | 两条路径合并成一条：选点 → 从证据表取块 |
| 删 `_plan_section_quotas` / `_plan_quizzes_by_section` | 被选点取代（`_plan_quiz_sources` 也删，它做的是同一件事的弱版） |
| `_support_evidence` | **删**，改成按 `knowledge_point_evidence.chunk_id` 取块 |
| `_weak_sections` / `_weakness_of` / `_section_usage` | 删（节不再是单位） |
| `MAX_QUIZZES_PER_SECTION` | 保留（装配用） |
| `MAX_QUIZZES_PER_POINT` | 2 → 1 |
| `_render_topic_hint` 的「第 N 页」分支 | 改成「第 N 题」或章节名 |

### 5.1 顺带还掉的欠账

`_support_evidence(point, chunks)` 现在只在"传进来的 chunks"里找，无节路径下只有抽样的 5 段 → 24 个点里大部分拿不到原文。

改成直接从证据表取：

```sql
SELECT c.id, c.content, c.page_number, c.section_idx, c.heading_path
  FROM knowledge_point_evidence e
  JOIN chunks c ON c.id = e.chunk_id
 WHERE e.point_id = ANY(:point_ids)
 ORDER BY e.point_id, c.chunk_index, c.id
```

还要**过滤掉没有证据的点**（S5 的评审指出过这个缺口：文件删了证据跟着走，点表行可能还在）。

---

## 6. 验收（8 条，纯函数，不碰 LLM / DB）

记 `select(P, stats, used_sets, m, seed)`。

| # | 用例 | 断言 |
|---|---|---|
| 1 | 数量 | `select(20 个点, 空 state, [], 5)` 返回恰好 5 个互不相同的点 |
| 2 | 不重样 | N=20、m=5、C=2，前两套各用过 5 个互异点 → 第三套与前两套无交集 |
| 3 | 补弱 | A、B 都不在冷却期、曝光相同；A 最近 10 次错 9、B 错 1；m=1 → 返回 A |
| 4 | 覆盖 tiebreak | A、B 都无作答；A 曝光 3 次、B 曝光 0 次；m=1 → 返回 B |
| 5 | 掌握压底 | M（attempts=4、err=0.2，已掌握）与 U（无作答）都在池里；m=1 → 返回 U |
| 6 | 冷启动覆盖 | N=7、m=5、C=2、历史全空；连跑 2 套，两套并集 = 全部 7 个点 |
| 7 | 冷却不足放宽 | N=5、m=5、C=2，上一套用了全部 5 个 → 仍能返回 5 个点 |
| 8 | 确定性 | 相同 `(输入, seed)` 两次输出相同；不同 seed 允许不同 |

**外加两条集成验收**（碰库）：

| # | 用例 | 断言 |
|---|---|---|
| 9 | 证据从表取 | 出了一个题的点，其 `evidence` 来自 `knowledge_point_evidence.chunk_id`，不是同节随机块 |
| 10 | 无证据的点被排除 | 造一个证据被删（点表行还在）的点 → 不出现在候选里 |

---

## 7. 风险

| 风险 | 处置 |
|---|---|
| **坏题正反馈** | 一道有歧义的题会被反复判错 → `weak` 顶满 → 反复被选。冷却是唯一缓冲。**现在没有报错/拉黑通道，这是本单的天花板**，记进台账等下一单 |
| 参数全无依据 | 五个参数都标"暂定"；上线后看真实数据再调。**不许在文档里写成"根据经验"** |
| `N < 2M` 时必然重复 | 代码自动放宽冷却；UI 不该承诺"绝不重复" |
| 老数据 point_id 为 NULL | 接受一段未测过渡期；不回填 |
| 派生 SQL 变慢 | 两条触发条件同时成立再建缓存表 |
| 连续生成不答题 | 历史不变、冷却只压上一套 → 两套之间可能重复。这是设计选择，不是 bug |

---

## 8. 现在不该做的（明确写下来，别以后被当成遗漏）

1. **任何需要拟合参数的模型**：FSRS 17 参数、BKT 4 参数、IRT 的 a/b/c。题是现生成的、没有稳定身份、历史近 0。
   **升级条件**：单用户单笔记本有效作答 ≥ 500 条 **且** 题目开始有稳定身份。
2. **每文件 ≥1 的硬约束求解器**（带约束装箱）。先用 soft 版本。
3. **建缓存表 / 汇总表**。等规模触发。
4. **间隔重复**（due date 那套）。需要"每天来一次"的使用事实，现在没有。

---

## 9. 界面

- 知识点 tab 里每行加一个「状态」：未测 / 薄弱 / 已掌握（与后端口径一致，不另算）
- 出题弹框不加旋钮（题量、题型、来源之外不暴露 `K`/`C`/`k`）
- 卡片详情不解释"为什么选了这个点"（口径太细，界面说不清）
