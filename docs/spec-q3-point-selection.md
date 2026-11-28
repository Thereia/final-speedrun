# Q3 施工单：按知识点选点（补弱 + 覆盖 + 随机）v5

> 2026-11-28。**不新增迁移、不建新表、没有硬性拦截。**
> 上游：S5 已合并。机制依据 `docs/research/research-practice-selection.md`。
> 算法经 `astra-cases` 四轮裁决 + 一轮审计；v5 修掉审计里的两处必须改。

---

## 0. 一句话

**选点单位从「节」换成「知识点」；所有约束都是乘性因子，没有一条硬拦。**

每个点一个分数，每选走一道题相关分数就缩水。缩水自然产生轮转、跨文件铺开、同节不挤，**不需要任何 `if 超限就排除` 的分支**。

### 0.1 v5 修掉的两处（审计发现的）

**① `weak × exposure` 在"错 3 次"处精确抵消（方向反了）**

```
weak = 0.8 需要 n=3, wrong=3 → 那时 used_count ≥ 3
exposure(3) = 1/(1+0.2×3) = 0.625
score = 0.8 × 0.625 = 0.50  ← 恰好等于"从未考过"
used=4 → 0.444 < 0.5，被未考点反超
```

**系统奖励"错一次"却放弃"一直错"。** 修：`β` 从 0.2 降到 **0.1**。

```
exposure(3) = 1/1.3 = 0.769 → 0.8 × 0.769 = 0.615 > 0.5  ✓ 仍优先
exposure(7) = 1/1.7 = 0.588 → 0.8 × 0.588 = 0.470 < 0.5  ✓ 用到第 7 次才让位给覆盖
```

**② 「上两套可以反超」是死的（我上一轮把它杀掉的）**

```
原来的算：0.8 × decay(2)=0.65 = 0.52 > 0.5     ← 只算了 decay，漏了 exposure
真实管道：上两套考过必然 used_count ≥ 1 → exposure ≥ 0.909
         0.8 × 0.65 × 0.909 = 0.473 < 0.5      ← 从来不成立
```

修：`decay(2)` 从 0.65 改回 **0.8**。

```
0.8 × 0.8 × 0.909 = 0.582 > 0.5  ✓ 现在真的能反超
```

**并且复核 §1.4 那条保证没被破坏**：

```
刚考过：0.8 × 0.5 × 0.909 = 0.364 < 0.5  ✓ 仍严格排在未考点之后
```

### 0.2 v5 修掉的三处接缝（审计发现的）

| 编号 | 问题 | 修法 |
|---|---|---|
| **F4** | `used` 若读 `quiz_set_knowledge_points`，会数到"全部候选点"——因为 `_seed_file_points` 在选点**前**就把所有提炼点复制进去了 → 每套所有点都被标成"刚考过"、曝光全体 +1，轮转瘫痪 | `used` CTE 改读 **`quizzes.knowledge_point_id`**（实际生成的题）。`quiz_set_knowledge_points` 继续用于详情页展示，但**不参与**选点信号 |
| **F5** | 选点 SQL 没按 `file_ids` 过滤 → 会出到用户没勾选的课件上 | 证据的 `LATERAL` 里加 `c.file_id = ANY(:file_ids)`。点的文件归属按证据块判，且限定在勾选范围内 |
| **topic** | 新流程里两处用法都变死参数（提炼已预完成、每题都有知识点），spec 全文没提 | 见 §3.4：作为软因子 ×1.5，匹配不上就是 1.0 |

### 0.3 依据分档

| 部分 | 依据 |
|---|---|
| 曝光控制 / 内容平衡 / 取前 k 再随机 | CAT 的 exposure control、content balancing、randomesque 的**退化版** |
| `α = 1` | **有推导**：未知 = 0.5；且保证 `weak < 1`（§1.4）与 `weak > 0` |
| `decay(1) = 0.5` | **有推导**：保住「刚考过严格排最后」的最大值 |
| 点内 `0.25` | **有推导**：`≈ min_weak / max_weak = 0.2 / 0.8` |
| `decay(2) = 0.8` | **有推导**：要让"上两套 + 很弱"能反超未考点，须 `> 0.75` |
| `β = 0.1` | **有推导**：要让"错 3 次"仍优先（`0.8 × exposure(3) > 0.5`），须 `β ≤ 0.1` |
| `K = 3`、`k = 2`、文件 `0.5`、节 `2/0.5` | **暂定，无实验依据** |
| 用「平滑错误率」当薄弱信号 | **无对应物**：CAT 用 IRT 估计 θ̂，我们的题现生成、没有校准难度 |
| 不拟合 FSRS / BKT / IRT | 明确不做 |

---

## 1. 算法

```
select_points(notebook_id, user_id, file_ids, M, topic, set_no) -> list[point]

① 派生状态（一条 SQL，见 §2.1）
   { point_id, file_id, section_idx, weak, used_count, sets_since_last_use, topic_hit }

② 迭代 M 次
   for i in 1..M:
       for p in 候选:
           score[p] = weak(p)
                    × decay(sets_since_last_use(p))
                    × exposure(used_count(p))
                    × topic_factor(p)              # 匹配 = 1.5，否则 1.0
                    × 0.25 ** point_cnt[p]
                    × 0.50 ** file_cnt[file_id(p)]
                    × 0.50 ** max(0, sec_cnt[section(p)] - 2)
       topk = 分数最高的 k=2 个（同分按 point_id 决胜）
       q = 用 seed(user_id, notebook_id, set_no, i) 从 topk 随机取 1
       picked.append(q)
       point_cnt[q] += 1; file_cnt[file(q)] += 1; sec_cnt[section(q)] += 1

③ 返回 picked
```

### 1.1 `weak`（Laplace 平滑）

```python
weak = (wrong + ALPHA) / (n + 2 * ALPHA)
# n=0 → 0.50；n=1 全错 → 0.67；n=3 全错 → 0.80；n=3 全对 → 0.20
```

因为 `K = 3`，所以 `n ≤ 3`，于是 **`weak ∈ [0.2, 0.8]`**。这是点内 `0.25` 的依据。

**两条硬性质**（§1.4 依赖）：`α > 0` 时 `weak` 严格小于 1；`α ≥ 1` 时 `weak` 恒大于 0。

### 1.2 两个跨套因子

```python
def decay(sets_since_last_use):
    if sets_since_last_use == 1: return 0.5    # 上一套
    if sets_since_last_use == 2: return 0.8    # 上两套
    return 1.0                                 # 从未出现（0）或 ≥3 套

def exposure(used_count):
    return 1.0 / (1.0 + 0.1 * used_count)
    # 1 次 0.909 / 3 次 0.769 / 7 次 0.588 / 10 次 0.500
```

**`decay(0)` 与 `decay(1)` 是相反的意思**：`0` = 从未出现（1.0），`1` = 上一套出现过（0.5）。SQL 里 `set_index` 是 `1 = 最新`，`COALESCE(MIN(set_index), 0)` 天然给出这个映射。

**两个维度不重复**：`decay` 管多久没考（LRU），`exposure` 管总共考几次（LFU）。一个"每 3 套用一次、从不缺席"的点能躲过 `decay`，躲不过 `exposure`。

### 1.3 三个套内因子

```
点：本套该点每出 1 题   ×0.25
文件：本套该文件每出 1 题 ×0.50
节：本套该节超过 2 题后，每多 1 题 ×0.50
```

**点为什么是 0.25**：`weak` 区间 `[0.2, 0.8]`，最弱 / 最不弱 = 4 倍。`×0.5` 只减半，一个 `weak=0.8` 的点选一次后是 0.4，仍压过所有 `weak=0.2` 的点（连选 3 次概率约 12%）。`×0.25` 让它一次就跌破所有对手的下限。

**三个粒度用同一个机制**，不是三条规则。

### 1.4 两条保证

**① 「刚考过的点严格排在所有从未考过的点之后」**

```
worst case：weak=0.8, decay(1)=0.5, exposure(1)=0.909 → 0.364
从未考过：  weak ≤ 0.8, decay=1.0,  exposure=1.0     → ≥ 0.2
```

右侧最低可以到 0.2（`weak=0.2` 的未考点），所以严格说这条只在"未考点的 weak 不太低"时成立。**准确表述**：

```
一个刚考过的点，分数必然低于 weak ≥ 0.46 的未考点
（0.364 / (1.0 × 1.0) = 0.364 → 未考点 weak > 0.364 就排在它前面）
```

对"从未考过"的点（`weak=0.5`）**必然**排在它前面。**这是 §6 #3 断言的准确形式。**

**② 「分数恒为正」**

`weak > 0`（α ≥ 1）、`decay > 0`、`exposure > 0`、三个套内因子 > 0、`topic_factor ≥ 1` → `score` 恒 > 0 → 候选永不为空 → 永远出得满 M 道。

**这就是"没有硬拦也没有边界"的根本原因。**

---

## 2. 状态：不建表，全部派生

### 2.1 派生 SQL（v5 修了 F4、F5）

```sql
WITH sets_ordered AS (
  SELECT id, ROW_NUMBER() OVER (ORDER BY created_at DESC, id DESC) AS set_index
    FROM quiz_sets WHERE notebook_id = :nid
),
-- 必须穿过 quiz_set_knowledge_points：quizzes.knowledge_point_id 指向的是
-- quiz_set_knowledge_points.id（每套新建一批行），不是笔记本点 id。
-- 直接按 q.knowledge_point_id 分组会把同一个笔记本点当成每套一个不同的点。
attempts AS (
  SELECT k.point_id AS point_id, h.is_correct,
         ROW_NUMBER() OVER (PARTITION BY k.point_id
                            ORDER BY h.created_at DESC, h.attempt_number DESC) AS rn
    FROM user_quiz_history h
    JOIN quizzes q ON q.id = h.quiz_id
    JOIN quiz_set_knowledge_points k ON k.id = q.knowledge_point_id
   WHERE h.user_id = :uid AND h.notebook_id = :nid
     AND h.judge_status = 'done'
     AND k.point_id IS NOT NULL
),
recent AS (
  SELECT point_id,
         SUM(CASE WHEN NOT is_correct THEN 1 ELSE 0 END) AS wrong,
         COUNT(*) AS n
    FROM attempts WHERE rn <= :K GROUP BY point_id
),
-- F4 修：曝光必须来自「实际生成的题」，不是「候选清单」
-- 同上，必须穿过中间表；F4 修的是"读哪张表"，这里修的是"按哪个字段分组"
used AS (
  SELECT k.point_id AS point_id,
         MIN(so.set_index) AS sets_since_last_use,
         COUNT(*)          AS used_count
    FROM quizzes q
    JOIN quiz_set_knowledge_points k ON k.id = q.knowledge_point_id
    JOIN sets_ordered so ON so.id = q.set_id
   WHERE k.point_id IS NOT NULL
   GROUP BY k.point_id
)
SELECT nkp.id                              AS point_id,
       COALESCE(r.wrong, 0)                AS wrong,
       COALESCE(r.n, 0)                    AS n,
       COALESCE(u.sets_since_last_use, 0)  AS sets_since_last_use,
       COALESCE(u.used_count, 0)           AS used_count,
       ev.file_id                          AS file_id,
       ev.section_idx                      AS section_idx,
       ev.heading_path                     AS heading_path,
       nkp.name                            AS name
  FROM notebook_knowledge_points nkp
  LEFT JOIN recent r ON r.point_id = nkp.id
  LEFT JOIN used   u ON u.point_id = nkp.id
  JOIN LATERAL (                                   -- F5 修：按勾选文件过滤
        SELECT c.file_id, c.section_idx, c.heading_path
          FROM knowledge_point_evidence e
          JOIN chunks c ON c.id = e.chunk_id
         WHERE e.point_id = nkp.id
           AND c.file_id = ANY(CAST(:file_ids AS uuid[]))
         ORDER BY c.chunk_index, c.id
         LIMIT 1
       ) ev ON true                                -- INNER：无证据/不在勾选范围内的点直接排除
 WHERE nkp.notebook_id = :nid
```

`JOIN LATERAL ... ON true` 是内连接，**顺手把"没有证据"和"证据不在勾选文件里"两类点都排除了**，不用另写过滤。

### 2.2 `_seed_file_points` 的定位（F4 的关键）

```
保留，但它只负责两件事：
  ① 提炼（ensure_file_points）—— 题库从哪来，必须留
  ② 把点复制进 quiz_set_knowledge_points —— 只服务详情页「本套覆盖的知识点」

它复制的是**全部候选点**，所以绝不能拿它当「曝光」信号。
曝光读 quizzes.knowledge_point_id（实际出了题的）。
```

### 2.2b 两个 CTE 的分组字段（v5 补，最容易错的一处）

```
quizzes.knowledge_point_id → quiz_set_knowledge_points.id   （不是笔记本点 id）
quiz_set_knowledge_points.point_id → notebook_knowledge_points.id
```

`quiz_set_knowledge_points` 是**每套新建一批行**的，所以按 `quizzes.knowledge_point_id` 分组会把同一个笔记本点当成每套一个不同的点 → `used_count` 恒为 1、`sets_since_last_use` 恒为 1、最后 JOIN `nkp.id` 一个都对不上 → **全员 n=0/weak=0.5，选点退化成随机，且不报错**。

两个 CTE 都必须 `JOIN quiz_set_knowledge_points k ON k.id = q.knowledge_point_id`，再 `GROUP BY k.point_id`。

顺带把老数据也处理了：P1 之前的行 `k.point_id` 是 NULL，`WHERE k.point_id IS NOT NULL` 自然排除。

### 2.3 不存表的两个代价

**① P1 之前的老行**（`quiz_set_knowledge_points.point_id` 为 NULL）进不了 per-point 统计。**接受**，不回填。

**② 规模上去会慢**：单笔记本点数 > 500 **或** 单用户历史 > 10 万行，同时成立才建缓存表。

---

## 3. 参数

### 3.1 四个有推导的

| 参数 | 值 | 推导 |
|---|---|---|
| `ALPHA` | **1** | 未知 = `(0+1)/(0+2)` = 0.5；保证 `weak ∈ (0,1)`。**不许降到 0** |
| `decay(1)` | **0.5** | 要保住「刚考过排最后」，须 `decay(1) × max(weak) × max(exposure) < 0.5` |
| `decay(2)` | **0.8** | 要让「上两套 + 很弱」能反超未考点，须 `> 0.75` |
| 点内 base | **0.25** | `≈ min_weak / max_weak = 0.2 / 0.8` |

### 3.2 一个由审计反推的

| 参数 | 值 | 推导 |
|---|---|---|
| `β`（exposure） | **0.1** | 要让「错 3 次」（`weak=0.8, used=3`）仍优先于未考点，须 `0.8 / (1+3β) > 0.5` ⟹ `β < 0.2`。取 0.1 留余量：`used=7` 才让位给覆盖 |

### 3.3 暂定无依据的

| 参数 | 值 |
|---|---|
| `K`（窗口） | **3** |
| `k`（top-k） | **2** |
| 文件内 base | **0.50** |
| 节免费额度 / base | **2 题 / 0.50** |
| `topic` 加分 | **1.5** |

### 3.4 `topic` 的处理（F4 之一）

**现在两处用法在新流程里都是死的**：`_render_extraction_prompt`（提炼已预完成）、`_render_topic_hint`（每题都有知识点）。

**改成软因子**：

```python
def topic_factor(point, topic: str | None) -> float:
    """用户填的方向只做加分，不做过滤。匹配不上就是 1.0。"""
    if not topic:
        return 1.0
    haystack = f"{point.name} {point.heading_path or ''}"
    return 1.5 if any(word in haystack for word in topic.split()) else 1.0
```

**标注：匹配方式粗糙（分词后子串匹配），暂定。** 它的作用是"想让题目偏某章时更容易命中"，不是"只考那一章"。界面文案要写明这点。

---

## 4. 五类边界

| 边界 | 实际行为 |
|---|---|
| `M > N`（10 点要 20 题） | 前 `N` 轮各点 1 题；之后所有点都被 `0.25` 缩过水、回到同一量级 → 按 `weak` 再轮。每点约 `⌈M/N⌉` 题。**不 partial、不拒绝建卡** |
| `N = 1` | M 轮全选它 → M 道同点题。**生成层要能对同一点出 M 道不同的题**，不能就在生成层降 M |
| 全部已掌握 | `weak` 都小但非 0 → 排序退化为 `exposure × decay` → 覆盖轮转 |
| 所有点同分（冷启动） | 全 0.5 → top-2 按 `point_id` 决胜 + 随机。**如果 `point_id` 是自增整数，会变成"上传顺序优先"的固定偏置**——需确认 id 类型；若是自增，分数里加一项 `jitter(seed, p)` 破序 |
| `F > M`（6 份文件 5 题） | 文件因子让每题尽量落不同文件 → 最多覆盖 M 份。"每文件 ≥1"的无解前提自动消失 |

**另一个已知退化（记录即可）**：`N` 很小、连选到第 10+ 题时分数塌到 `0.001` 量级，排序退化为 `point_id` 顺序，随机性名存实亡。不崩，但"随机"是假的。

---

## 5. 要改的代码点

| 位置 | 改什么 |
|---|---|
| 新模块 `services/point_selection.py` | 纯函数：`compute_weak`、`decay`、`exposure`、`topic_factor`、`point_score`、`select_points`。不碰 DB |
| `quiz_generation_service.py` 新增 `_select_points_sql` | §2.1 那条 SQL |
| `prepare_quiz_sources` | 两条路径合成一条：选点 → 从证据表取块 → 出题 |
| 删 `_plan_section_quotas` / `_plan_quizzes_by_section` / `_plan_quiz_sources` | 被选点取代 |
| 删 `_support_evidence` | 改成按 `knowledge_point_evidence.chunk_id` 取块（且限定 `file_ids`） |
| 删 `_weak_sections` / `_qualifies_as_weak` / `_section_usage` | 节不再是单位 |
| `_render_topic_hint` | 删（topic 改成选点因子）；只在"链路降级成凭常识出题"时当作 flavor |
| `MAX_QUIZZES_PER_SECTION` | 语义改成「免费额度 2」 |
| `MAX_QUIZZES_PER_POINT` | **删**（被 0.25 缩水取代） |
| `_seed_file_points` | **保留**，但注释写明"只服务详情页展示，不参与选点信号" |

### 5.1 证据取块

```sql
SELECT e.point_id, c.id, c.content, c.page_number, c.section_idx, c.heading_path
  FROM knowledge_point_evidence e
  JOIN chunks c ON c.id = e.chunk_id
 WHERE e.point_id = ANY(:point_ids)
   AND c.file_id = ANY(:file_ids)
 ORDER BY e.point_id, c.chunk_index, c.id
```

---

## 6. 验收

### 6.1 纯函数（不碰 LLM / DB）

| # | 用例 | 断言 |
|---|---|---|
| 1 | 数量 | 20 点、无历史、`M=5` → 恰好 5 个 |
| 2 | 本套不重复（倾向） | 全 0.5、20 点、`M=5` → 5 个互不相同 |
| 3 | **刚考过必排最后** | `weak=0.8`、上一套刚考过 → **必然排在所有 `weak ≥ 0.5` 的未考点之后**（准确形式见 §1.4） |
| 4 | **上两套可以反超** | `weak=0.8`、上两套考过、`used_count=1` → `0.8×0.8×0.909 = 0.582` > 未考点 0.5 |
| 5 | 补弱（错 1 次） | A 错 1（`weak=0.67`）、B 从未 → `M=1` 返回 A |
| 6 | **补弱（错 3 次，v5 新增）** | A `weak=0.8, used=3`（`0.615`）、B 从未（`0.5`）→ `M=1` **返回 A**（这是 F2 的修复目标） |
| 7 | **覆盖（错 7 次，v5 新增）** | A `weak=0.8, used=7`（`0.470`）、B 从未 → `M=1` 返回 **B** |
| 8 | 覆盖 tiebreak | 都无作答、都从未考过；A 曝光 0、B 曝光 10 → `M=1` 返回 A |
| 9 | `M > N` 分布 | 10 点、`M=20` → 20 个；每点 2 次；**弱的点不比强的少、没有任何点被选 3 次** |
| 10 | `N = 1` | 1 点、`M=5` → 5 个（全是它） |
| 11 | `F > M` | 6 文件、5 题 → 覆盖 5 份不同文件 |
| 12 | **文件因子压热点** | 同分两点，A 在已出 3 题的文件里、B 在 fresh 文件里 → `M=1` 返回 B |
| 13 | **节因子顺序** | 同分两点，A 在已出 2 题的节里、B 在 fresh 节里 → `M=2` 时第 2 个选 B |
| 14 | 全部已掌握 | 所有点 `weak=0.2` → 不崩，按 exposure/decay 轮转 |
| 15 | 分数恒正 | 任意输入下 `score > 0` |
| 16 | `weak` 严格小于 1 | `compute_weak(1000, 1000) < 1.0` |
| 17 | **`topic` 命中加分** | 点名含 topic 词 → `topic_factor = 1.5`；不含 → 1.0；`topic=None` → 1.0 |
| 18 | 确定性 | 相同 `(输入, seed)` 两次输出相同；不同 seed 允许不同 |

### 6.2 集成（碰库）

| # | 用例 | 断言 |
|---|---|---|
| 19 | 证据从表取 | 出了题的点，evidence 来自 `knowledge_point_evidence.chunk_id` |
| 20 | 无证据的点被排除 | 证据被删（点表行还在）的点不出现 |
| 21 | **`file_ids` 过滤** | 点只在不勾选的文件里有证据 → 不出现在候选里 |
| 22a | **分组字段正确** | 同一个知识点在两套里各出过 1 题 → `used_count == 2`、`sets_since_last_use == 1`（不是 1 和 1） |
| 22 | **曝光只数实际出题** | 建一套 5 题后，`_seed_file_points` 复制了 20 个点进 `quiz_set_knowledge_points`，但 `used_count` 只对这 5 个 +1（读 `quizzes`） |
| 23 | 老数据不炸 | `point_id` 为 NULL 的历史行存在时，选点照常返回 |

---

## 7. 风险

| 风险 | 处置 |
|---|---|
| **坏题正反馈** | 有歧义的题一直被抽、一直错、`weak` 一直高。**本单最硬的洞，不修**（§7.1） |
| **"我又错了它反而不考了"** | `β` 太大会让这条出现（v5 已把 β 从 0.2 降到 0.1，改到"错 7 次才让位"）。**这是最可能被当成 bug 报的第二条，改 β 前先看这个** |
| **"怎么又考这个点"** | 软重复：候选全在最近两套出现过时最弱的会连续出现。**最可能被报的第一条**；UI 不承诺「绝不重复」 |
| **"题全来自同一份课件"** | 文件因子 0.5 偏软，弱项扎堆的热点文件可能霸屏（审计 F3）。先上线看 |
| 参数多半无依据 | 五个有推导（`α`/`decay(1)`/`decay(2)`/`β`/点内 0.25），其余标「暂定」 |
| `topic` 匹配粗糙 | 分词子串匹配，命中率低但不误伤。界面文案要写"只影响倾向，不限制范围" |
| 冷启动若 `point_id` 是自增 | 会变成"上传顺序优先"的固定偏置。先确认 id 类型 |
| 老数据 `point_id` 为 NULL | 接受未测过渡期，不回填 |
| `α` 被误降到 0 | 同时破坏两条保证。写成常量 + 单测钉住 |

### 7.1 坏题为什么不在本单修

按点拉黑会把一个真难、确实不会的点永久放弃 → 把"补弱"废掉。且题没有稳定身份。正确做法是**用户侧报告入口**（要迁移 030），**排下一单**。

---

## 8. 上线后效果不好的排查顺序

| 顺序 | 参数 | 症状 |
|---|---|---|
| 1 | `β` | 弱项不出现 / 补弱无效（唯一能反向废掉目标的参数） |
| 2 | `decay(2)` | 覆盖太保守 / 弱项要等很久才回来 |
| 3 | `K` | 答错一次就疯考 / 答对一次就再也不考 |
| 4 | 点内 `0.25` | 同一套里同一点连出 2–3 题 |
| 5 | 文件 `0.5` | 题集中在一份文件 |

---

## 9. 现在不该做的

1. **任何需要拟合参数的模型**：FSRS / BKT / IRT。升级条件：单用户单笔记本有效作答 ≥ 500 条 **且** 题目有稳定身份。
2. **任何硬性拦截**。已全变乘性因子，不要因"看起来更好控制"加回来。
3. **建缓存表**。等规模触发。
4. **间隔重复**（due date）。需要「每天来一次」的使用事实。
5. **坏题拉黑**（要迁移，见 §7.1）。
6. **衰减函数改指数形式**。三档查表更好测。

---

## 10. 界面

- 知识点 tab 每行加「状态」：未测 / 薄弱 / 已掌握（与后端口径一致）
- 出题弹框的「主题」文案改成：**只影响题目倾向，不限制考点范围**
- 出题弹框不暴露 `α` / `K` / `decay` / `β` / `k`
- 卡片详情不解释「为什么选了这个点」
