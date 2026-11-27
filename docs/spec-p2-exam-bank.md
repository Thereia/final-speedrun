# P2 施工单：试卷变题库（知识点以课件为准）v3

> 2026-11-27。迁移 **028**。上游：P1 已完成（知识点在笔记本级，旧文件级表已删）。
> 探针：`docs/probe-exam-split.md`（4/6 可切；答案卷与试卷同构；答案按出现顺序配对；课件被「（N 分）」挡住）。

---

## 0. 一句话

**试卷不再自己造知识点**：它的每道题去对齐笔记本里已有的知识点（闭集分类）；切不动的卷子退回按页，行为与今天相同。

---

## 1. 现状与目标

| | 现在（A） | P2 之后（B） |
|---|---|---|
| 试卷的知识点 | 每套卡按页现提炼（`mode="exam"`） | **不提炼**，指向课件的知识点 |
| 出题单元 | 页 | **题**（`by_question`）/ 页（`by_page`） |
| 引用 | 「第 3 页」 | 「第 3 题（第 2 问）」 |
| 跨源关联 | 无 | 有（同一套点） |

---

## 2. 数据模型（迁移 028）

### 2.1 新表 `exam_questions`

```
id               uuid PK
file_id          uuid NOT NULL → files(id) ON DELETE CASCADE
number           smallint NOT NULL     -- 大题号 1,2,3
label            varchar(20) NOT NULL  -- 原始写法「三、」/「三.」
sub_number       smallint NOT NULL     -- 小问号；整大题无小问用 **0**
stem             text NOT NULL
answer           text NULL
page_from        smallint NOT NULL
page_to          smallint NOT NULL
created_at       timestamptz NOT NULL
UNIQUE (file_id, number, sub_number)
```

**`sub_number` 用 0 而不是 NULL**（v3 修）：PG 的 `UNIQUE` 默认 NULL 互不相同，用 NULL 表示"整大题"会让重解析产生双份题。用 0 之后唯一约束真的生效。

**没有额外索引**（v3 修）：`(file_id, number, sub_number)` 的唯一约束本身就是 `(file_id, number)` 的前缀，单独建 `INDEX (file_id, number)` 多余。

### 2.2 新表 `exam_classifications`（"这卷在这个笔记本里标过了"）

```
notebook_id        uuid NOT NULL → notebooks(id) ON DELETE CASCADE
file_id            uuid NOT NULL → files(id) ON DELETE CASCADE
classified_at      timestamptz NOT NULL
classified_count   smallint NOT NULL   -- 标上了的题数
unclassified_count smallint NOT NULL   -- 选不出点的题数
PRIMARY KEY (notebook_id, file_id)
```

**为什么需要这张表**（v3 修，评审点出的致命洞）：分类是**按笔记本**的（`point_id` 是笔记本级的），而"某题有没有被标"不能靠 `NOT EXISTS (证据行)` 反推——`points` 为空的题本来就没有证据行，于是每次触发都会重发整卷，而"未归类比例高"的卷子正是最贵的。

有了哨兵表，"标过没有"是**直接读的**，不是反推的。

### 2.3 `knowledge_point_evidence` 扩列

现有形状（`migrations/026:107-118`，已上线）：

```sql
chunk_id  uuid NOT NULL REFERENCES chunks(id) ON DELETE CASCADE
CONSTRAINT uq_knowledge_point_evidence_point_chunk UNIQUE (point_id, chunk_id)
CREATE INDEX ix_knowledge_point_evidence_chunk ON (chunk_id)
```

改造（**先 DROP 再 ADD，天然幂等**）：

```sql
-- 1. chunk_id 放松
ALTER TABLE knowledge_point_evidence ALTER COLUMN chunk_id DROP NOT NULL;

-- 2. 加列
ALTER TABLE knowledge_point_evidence
  ADD COLUMN IF NOT EXISTS exam_question_id uuid
    REFERENCES exam_questions(id) ON DELETE CASCADE;

-- 3. 恰好一个非空：先 DROP 再 ADD（PG 没有 ADD CONSTRAINT IF NOT EXISTS）
ALTER TABLE knowledge_point_evidence
  DROP CONSTRAINT IF EXISTS ck_knowledge_point_evidence_one_target;
ALTER TABLE knowledge_point_evidence
  ADD CONSTRAINT ck_knowledge_point_evidence_one_target
  CHECK ((chunk_id IS NOT NULL) <> (exam_question_id IS NOT NULL));

-- 4. 同一 (点, 题) 只记一次
ALTER TABLE knowledge_point_evidence
  DROP CONSTRAINT IF EXISTS uq_knowledge_point_evidence_point_question;
ALTER TABLE knowledge_point_evidence
  ADD CONSTRAINT uq_knowledge_point_evidence_point_question
  UNIQUE (point_id, exam_question_id);

CREATE INDEX IF NOT EXISTS ix_knowledge_point_evidence_question
  ON knowledge_point_evidence (exam_question_id);
```

**三条注意**：

- **加 CHECK 前先断言无脏行**：`SELECT count(*) FROM knowledge_point_evidence WHERE chunk_id IS NULL` 必须为 0。不为 0 就停下报告（CHECK 会立刻全表校验，违例报 `23514`，期间持 `SHARE ROW EXCLUSIVE` 锁挡写）。
- **不要照抄 026 的 `to_regclass` 守卫**：`to_regclass` 按表/索引名查，看不见约束。026 里那条 FK 守卫用的是 `DO $$ ... pg_constraint ... $$`（`026:158-170`），但它 `WHERE conname = '...'` **没带 `conrelid`**，照抄会误判别表同名约束。本单统一用 `DROP CONSTRAINT IF EXISTS` 再 ADD。
- **UNIQUE 的 NULL 语义**：`(point_id, exam_question_id)` 对 `exam_question_id IS NULL` 的课件行不设防（NULLS DISTINCT）。它只保护题目行，这是期望行为。

### 2.4 `files` 加一列

```
exam_layout  varchar(16) NULL   -- NULL / 'by_question' / 'by_page'
```

### 2.5 `quizzes` 加一列（"第 N 题"要存得下）

```
exam_question_id  uuid NULL → exam_questions(id) ON DELETE SET NULL
```

**为什么加列**（v3 修）：§6 要在卡片上显示「第 3 题（第 2 问）」，而 `quizzes` 现在只有 `source_chunk_ids` / `source_pages`，没有地方放题目 id。塞进 JSONB 是骗自己。

### 2.6 `storage/models.py` 必须同步改

**这一条 v2 完全漏了**（评审点出）：`KnowledgePointEvidence.chunk_id` 现在是 `nullable=False`（`models.py:879-883`），也没有 CHECK 和第二条唯一约束。新库走 `create_all` 时：

- `chunk_id` 仍是 NOT NULL → 第一次写题目证据直接 `23502`
- 没有 CHECK → 两列都空也能插
- 验收 #8 在新库上是假绿

所以 models.py 要加：`nullable=True`、`exam_question_id` 列、`__table_args__` 里的 `CheckConstraint` 与 `UniqueConstraint`。

---

## 3. 解析（确定性规则，不调模型）

### 3.1 文档身份

```
答案卷：题干为空的大题数 ≥ 2，或页脚 n/m 缺失
试卷：其余
混合（题目与答案同文件）：遇「参考答案」「参考答案及评分标准」「解答：」切到答案区
```

### 3.2 切分

```
大题：^[一二三四五六七八九十]+\s*[、.．]      也接受无分数（探针：a392aaa5 没有分数）
小问：^[（(]\s*\d{1,2}\s*[）)]  或  ^\d{1,2}\.\s*$（独占一行、题面在下一行）
跨页：page_from/page_to 记区间，不切断
```

### 3.3 四道自校验（不过就 `by_page`）

1. 大题数 ≥ 2
2. 分数合计 == 100（无分数的卷子跳过）
3. 每道大题至少 1 个子问或 1 段题干
4. 带分数的题数 / 总题数 ≥ 0.8（挡住把课件当试卷切）

### 3.4 答案配对（v3 修两处）

```
按**出现顺序**配对，不按编号
计数器**按大题重置**（全文顺序配在三大题卷子上必错）
条数守卫：该大题答案条数 == 题数 才逐条配；否则这一大题 answer 全留 NULL，
          记 exam_answer_mismatch（可见、可统计）
```

为什么：探针发现 `9942df26` 大题三答案是 `(1)(2)(2)(3)(4)`（5 题 5 条，重号吃掉位置）、`9fe61c8f` 的 `(3)` 出现两次。一旦某大题答案数 ≠ 题数，第 k 条之后全线右移，而 `answer` 可空、配错不报错。

---

## 4. 闭集分类（唯一的模型调用）

### 4.1 触发（v3 重写）

```sql
-- 选"这个笔记本还没标过"的题库卷
SELECT q.id, q.file_id, q.number, q.sub_number, q.stem
  FROM exam_questions q
  JOIN files f ON f.id = q.file_id
 WHERE f.id = ANY(CAST(:file_ids AS uuid[]))
   AND f.exam_layout = 'by_question'
   AND NOT EXISTS (
         SELECT 1 FROM exam_classifications c
          WHERE c.notebook_id = :notebook_id
            AND c.file_id    = q.file_id)
 ORDER BY q.file_id, q.number, q.sub_number
```

**两个修正**（评审点出）：

- **带笔记本作用域**：`point_id` 是笔记本级的。一份卷挂在两本笔记本里时，A 标完不能让 B 认为"已标"。哨兵表的 PK 是 `(notebook_id, file_id)`，天然带作用域。
- **不用 `NOT EXISTS (证据行)`**：那是"看结果反推意图"，`points` 为空的题没有证据行，会导致每次重发。

### 4.2 调用

```
输入：该笔记本知识点（id + name）+ 该卷题干（number/sub、stem 前 80 字）
输出：{"mapping": [{"number":3,"sub":2,"points":[7,12]}, ...]}
约束：points 只能从给定 id 里选；选不出给空数组
```

一次一卷一次调用。写入：`knowledge_point_evidence(point_id, exam_question_id)` 用 `ON CONFLICT DO NOTHING`；然后写 `exam_classifications`（含 `unclassified_count`）。

### 4.3 背压（v3 补，评审点出缺）

```
并发：复用 file_points_service.EXTRACT_CONCURRENCY = 3 的进程级 Semaphore
预算：每卷一次调用，共用 worker 传进来的 _SOURCES_BUDGET_S（300s）绝对 deadline
超时/限流：接住 DeadlineExceeded 与 429 → 该卷不标，记 exam_classify_failed，本套继续
```

20 份卷不会一次发 20 个调用，最多 3 个在飞。

### 4.4 失败与告警

| 情况 | 处理 |
|---|---|
| 坏 JSON | 重试 1 次；仍失败则不标，记 `exam_classify_failed` |
| 某题 points 为空 | 允许（未归类），不报错 |
| 未归类比例 > 20% | 记 `exam_unclassified_high`，接口返回给前端提示 |
| 超时 / 429 | 不标，记 `exam_classify_failed`，本套照常出题 |

---

## 5. 出题改造（v3 重写）

### 5.1 按文件分派，不是按调用

```
对每个选中的试卷文件：
  exam_layout = 'by_question' → 题目路径
  exam_layout = 'by_page' 或 NULL → 页路径（现状，一行不改）
```

**混合套卡的处理（v3 明确取舍）**：

```
全部选中卷都是 by_question  → 走题目路径
只要有一份不是              → **整套走页路径**（现状）
```

理由：两套单元混在一条计划里会互相吞（见 §5.3）。这个取舍写进代码注释：混合选择时题库不生效，但**不会出错**，也不会静默丢题。

### 5.2 题目路径

```
① 该笔记本的知识点，筛出"有试卷证据"的
② 按点分题：复用 `_plan_quiz_sources`（点优先、每点 ≤ MAX_QUIZZES_PER_POINT）
③ 每个点选一道题：按 (number, sub_number) 升序取第一道未被本套用过的
④ 证据 = 该题题干；写 quizzes.exam_question_id
```

**不复用 `_plan_section_quotas`**（v3 修，评审点出）：它的单元轴是 `(file_id, int(section_idx|page))`（`_unit_key:844-860`），题目 id 塞进 `page_number` 会 `ValueError`（`int()`），塞 `page_from` 会被 `unit_by_key`（`:936-942`）静默合并。而"每点 ≤2 题"本来就在 `_plan_quiz_sources`（`:806-811`）里，不在配额函数里。

### 5.3 要改的代码点（七处，不是"一处分支"）

| 位置 | 改什么 |
|---|---|
| `:1792-1807` | 按**文件**分派（题目路径 / 页路径），不是整条链一个 `mode` |
| `:1986-2029` | 题目路径必须在 `missing` 之前**早退**，否则会触发 `_extract_knowledge_points`，"不提炼"当场破 |
| `:2032` | `_plan_quizzes_by_section` 换成 `_plan_quiz_sources` |
| `:2044` | `_support_evidence` 对题目无效，证据换成题干 |
| `:489-494` | `_render_topic_hint` 对 `past_exam` 固定写「第 N 页」，要按路径分支 |
| `:578-581` / `:757-759` | 题目路径没有模板也没有 chapter 分支，落到 material 模板 = 静默错 prompt |
| `:1867` | `_seed_file_points` 对 `source != "material"` 直接 return → **笔记本级的点从来没进过 `quiz_set_knowledge_points`**，而 §5.2 ① 要的点只在笔记本级表里 |

最后一条是 §5.2 的硬前提：要么放开这个早退（让试卷也把点搬进套卡表），要么让 `_load_points` 能直接读笔记本级。本单选**放开早退**——改动小，且 `_load_points` 的下游一行不改。

### 5.4 `_exam_units` 只对 by_page 文件跑

`_exam_units`（`:1793`）现在对**所有** `source=past_exam` 无条件造页单元。题目路径必须把它限定在 `by_page` 文件上，否则两套单元进同一个配额函数，`_unit_key` 去重时页单元先入为主（`:936-942`），题目单元整批被丢——表现是"题库上了但一道题都没用到"，且不报错。

### 5.5 回退

`by_page` / 切不动 / 无可选点 → 整套走现状（`sample_exam_pages` + `mode="exam"` 按页现提炼）。这条路径 P1 没动过，一行不改。

---

## 6. 界面

- 文件详情：`by_question` 显示「已按题导入 12 题」；`by_page` 显示「按页导入，共 5 页」
- 试卷卡片的题：引用显示「第 3 题（第 2 问）」（读 `quizzes.exam_question_id`）
- 未归类比例高：文件详情一行提示

---

## 7. 迁移 028

1. 建 `exam_questions`、`exam_classifications`
2. `knowledge_point_evidence` 扩列（先断言脏行数为 0）
3. `files` 加 `exam_layout`
4. `quizzes` 加 `exam_question_id`
5. `models.py` 同步（§2.6）
6. 全部可重复执行：建表用 `IF NOT EXISTS`、加约束用 `DROP CONSTRAINT IF EXISTS` + `ADD`
7. 新库走 `create_all`，第 1–6 步的表/列/约束都由 models.py 提供

**回滚顺序（v3 补，评审点出）**：

```
① 先删 exam_questions（级联删掉题目证据行）
② 再 ALTER COLUMN chunk_id SET NOT NULL      ← 必须排在第 ① 之后，否则 23502
③ 再删 exam_classifications、exam_layout、quizzes.exam_question_id
```

反过来做的话，还有题目证据行（`chunk_id IS NULL`）时设 NOT NULL 直接失败。

---

## 8. 验收

| # | 用例 | 断言 |
|---|---|---|
| 1 | 可切卷 | 用 fixture 造的卷子（不依赖 `uploads/files` 里的真实 PDF）：大题数、小问数、题干首句与预期一致 |
| 2 | 不可切卷 | `exam_layout='by_page'`，出题结果与今天逐项相同 |
| 3 | 答案卷 | 判成答案卷，不建题；混合文件按「参考答案：」切开后答案按大题内顺序配 |
| 4 | 分类 | 分类后该卷**每道题都能从「某个知识点」检索到**；未归类 ≤ 2/12 |
| 5 | 出题（有课件） | 引用是「第 N 题」，题干来自 `exam_questions`，`quizzes.exam_question_id` 非空 |
| 6 | 出题（无课件） | 整套回退按页，与现状一致 |
| 7 | 未归类告警 | 构造 3/12 未归类 → 触发 `exam_unclassified_high` |
| 8 | CHECK 生效 | 插一条两列都空 → **必须报错**；插一条两列都有值 → **必须报错** |
| 9 | 二次分类不重发 | 同一卷同一笔记本分类两次：第二次**不产生新的分类调用**，映射不变 |
| 10 | 两本笔记本 | 同一卷在两本笔记本：各标各的，A 标完不影响 B |
| 11 | 混合套卡 | 选一份 by_question + 一份 by_page → 整套走页路径，出的题带页码引用、不报错 |
| 12 | 迁移幂等 | 028 连跑两次：第二次无报错、不重复建（`test_migration_016.py` 的惯例） |
| 13 | 不回归 | 两套测试全绿（不写具体数字） |

---

## 9. 风险

| 风险 | 处置 |
|---|---|
| 切错（答案当题） | 四道自校验 + 答案区标记；不过就 `by_page` |
| 分类标错 | 只记映射、不改题干；错标只影响"按点选题"，不影响题本身 |
| 未归类比例高 | 告警 + 回退该点走页路径 |
| 分类打满预算 | 并发 3、共用 300s deadline、超时该卷不标（§4.3） |
| **分类成本的真实限流器** | 不是 `max_tokens`（现为 32000、截断单独记日志，已不是风险），而是 `_SOURCES_BUDGET_S = 300s`：一次出题能在预算内标完几卷，才是要量的数 |

---

## 10. 不做

- 题库管理界面
- 图片入库（只在问答里接）
- 跨文件的题去重
- 题目难度标注
- 混合套卡同时用两条路径（只保证"不出错"，不保证"题库生效"）
