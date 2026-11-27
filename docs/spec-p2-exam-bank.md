# P2 施工单：试卷变题库（知识点以课件为准）

> 2026-11-27。迁移 **028**。上游：P1 已完成（知识点升到笔记本级、旧表已删）。
> 探针依据：`docs/probe-exam-split.md`（4/6 可切；答案卷与试卷同构；答案必须按出现顺序配对）。

---

## 0. 一句话

**试卷不再自己提炼知识点**，它的题去对齐笔记本里已有的知识点（闭集分类）；切不动题的卷子退回按页，行为与今天相同。

---

## 1. 目标与边界

| | 现在（A） | P2 之后（B） |
|---|---|---|
| 试卷的知识点 | 每套卡按页现提炼（`mode="exam"`） | **不提炼**，指向课件的知识点 |
| 出题单元 | 页 | **题**（切得动时）/ 页（切不动时） |
| 引用 | 「第 3 页」 | 「第 3 题第 2 小问」 |
| 跨源关联 | 无（试卷的点与课件的点互不相认） | 有（同一套点） |

**不做**：试卷自己生成知识点；不做题库管理界面；不做图片入库。

---

## 2. 数据模型（迁移 028，纯加法）

### 2.1 新表 `exam_questions`

```
id          uuid PK
file_id     uuid NOT NULL → files(id) ON DELETE CASCADE
number      smallint NOT NULL        -- 大题号（1,2,3）
label       varchar(20) NOT NULL     -- 原始写法「三、」/「三.」
sub_number  smallint NULL            -- 小问号；整大题无小问为 NULL
stem        text NOT NULL            -- 题干
answer      text NULL                -- 参考答案（对不上留空）
page_from   smallint NOT NULL
page_to     smallint NOT NULL
created_at  timestamptz NOT NULL
UNIQUE (file_id, number, sub_number)
INDEX (file_id, number)
```

### 2.2 `knowledge_point_evidence` 扩列（P1 预留的位置）

现有形状（`migrations/026`，已上线）：

```sql
chunk_id  uuid NOT NULL REFERENCES chunks(id) ON DELETE CASCADE
CONSTRAINT uq_knowledge_point_evidence_point_chunk UNIQUE (point_id, chunk_id)
CREATE INDEX ix_knowledge_point_evidence_chunk ON (chunk_id)
```

要做的四步：

```sql
-- 1. 放松 NOT NULL（不是重建表）
ALTER TABLE knowledge_point_evidence ALTER COLUMN chunk_id DROP NOT NULL;

-- 2. 加列
ALTER TABLE knowledge_point_evidence
  ADD COLUMN IF NOT EXISTS exam_question_id uuid
    REFERENCES exam_questions(id) ON DELETE CASCADE;

-- 3. 恰好一个非空
ALTER TABLE knowledge_point_evidence
  ADD CONSTRAINT ck_knowledge_point_evidence_one_target
  CHECK ((chunk_id IS NOT NULL) <> (exam_question_id IS NOT NULL));

-- 4. 同一 (点, 题) 只记一次
ALTER TABLE knowledge_point_evidence
  ADD CONSTRAINT uq_knowledge_point_evidence_point_question
  UNIQUE (point_id, exam_question_id);

CREATE INDEX IF NOT EXISTS ix_knowledge_point_evidence_question
  ON knowledge_point_evidence (exam_question_id);
```

**注意三条**：

- 现有唯一约束名是 `uq_knowledge_point_evidence_point_chunk`、索引名 `ix_knowledge_point_evidence_chunk`，新的另起名（上面已写），不要复用。
- `ADD CONSTRAINT` 重复执行会报错，必须先查 `pg_constraint` 存在性（照 026 的 `to_regclass` 风格写守卫）。
- 第 3 步的 CHECK 在**已有数据**上会立刻校验：现有行 `exam_question_id` 全为 NULL、`chunk_id` 全非空，所以成立。但**如果将来有脏行两列都空**，这一步会失败——迁移前先 `SELECT count(*) WHERE chunk_id IS NULL` 断言为 0。

一条证据要么指向课件块、要么指向试卷题。**"点 → 出处"这个风向不变。**

### 2.3 `files` 加一列

```
exam_layout  varchar(16) NULL   -- null / by_question / by_page
```

- `by_question`：切题成功，题在 `exam_questions`
- `by_page`：切不动或判成答案卷，退回按页
- `null`：非试卷文件

---

## 3. 解析（确定性规则，不调模型）

### 3.1 文档身份

```
试卷 vs 答案卷 vs 混合：
  题干为空的大题数 ≥ 2        → 答案卷
  页脚 n/m 缺失               → 答案卷
  两者都不满足                → 试卷
混合（题目与答案同文件）：
  遇到「参考答案」「参考答案及评分标准」「解答：」开始切到答案区
```

### 3.2 切分（探针已验 4/6）

```
大题：^[一二三四五六七八九十]+\s*[、.．]          也接受无分数（a392aaa5 没有分数）
小问：^[（(]\s*\d{1,2}\s*[）)]  或  ^\d{1,2}\.\s*$（独占一行，题面在下一行）
跨页：一题跨页时 page_from/page_to 记区间，不切断
```

### 3.3 四道自校验（不过就判 `by_page`）

1. 大题数 ≥ 2
2. 分数合计 == 100（无分数的卷子跳过这条）
3. 每道大题至少 1 个子问或 1 段题干
4. **带分数的题数 / 总题数 ≥ 0.8**（挡住把课件当试卷切）

### 3.4 答案配对

**按出现顺序**配对第 k 条答案到第 k 个题，**不按编号**（探针：按编号 2 份全错）。

---

## 4. 闭集分类（唯一的模型调用）

### 4.1 时机与粒度

```
不需要在入库时做（那时笔记本可能还没有知识点）
触发：下次需要"这个知识点的题"时
  查该笔记本 exam_layout='by_question' 且无映射的题
  → 按卷分批，一卷一次调用
  → 整卷题一次标完（12 题 + 40 个点是很好的 prompt 规模）
```

**全量、不分片**：一次把该卷所有未标题目标完，避免"部分标完"的状态。

**触发查询（形状写死）**：

```sql
SELECT q.id, q.file_id, q.number, q.sub_number, q.stem
  FROM exam_questions q
  JOIN files f ON f.id = q.file_id
 WHERE f.id = ANY(CAST(:file_ids AS uuid[]))
   AND f.exam_layout = 'by_question'
   AND NOT EXISTS (
         SELECT 1 FROM knowledge_point_evidence e
          WHERE e.exam_question_id = q.id)
 ORDER BY q.file_id, q.number, q.sub_number
```

**必须有 `ix_knowledge_point_evidence_question (exam_question_id)`**（§2.2 第 4 步建），否则 `NOT EXISTS` 每次全表扫证据表。

### 4.2 调用形式

```
输入：笔记本知识点列表（id + name）+ 该卷题干列表（number/sub/stem 前 80 字）
输出：{"mapping": [{"number":3,"sub":2,"points":[7,12]}, ...]}
约束：points 只能从给定 id 里选；选不出就空数组
```

落库：`knowledge_point_evidence(point_id, exam_question_id)`，`ON CONFLICT DO NOTHING`。

### 4.3 失败与告警

| 情况 | 处理 |
|---|---|
| 模型回坏 JSON | 重试 1 次；仍失败则本卷不标，记 `exam_classify_failed` |
| 某题 points 为空 | 允许（= 未归类），不报错 |
| 未归类比例 > 20% | 记 `exam_unclassified_high`，接口返回给前端提示"可能超纲或课件不全" |

---

## 5. 出题改造（`source=past_exam`）

### 5.1 有知识点时

```
① 该笔记本的笔记本级知识点
② 按"本套卡可选"筛：有 ≥1 条试卷证据的点
③ 配额（等距取点，每点最多 2 题）
④ 每个点取一道题（MIN(exam_questions.number, sub_number) 作稳定选择）
⑤ 题干当证据，引用写「第 N 题（第 M 问）」
```

### 5.2 无知识点 / 该卷不可切 / 点没有题

**整条退回现状**：`sample_exam_pages` 按页覆盖，`mode="exam"` 按页现提炼知识点。一行不改。

### 5.3 新增第三档 `mode="exam_bank"`

**不能用 `mode="section"` 顶替。** 代码里 `mode` 同时决定四件事（`quiz_generation_service.py`）：

| 位置 | `section` | `exam` |
|---|---|---|
| `:578-580` | `chapter` 用 `heading_path` | 固定「未标注」、`section_idx` 留 NULL |
| `:751-757` | 按节定位片段 | 按页定位片段 |
| `:1957-1977` | 薄弱节参与 | 页级单元、薄弱节不参与 |

把试卷塞进 `section` 会把「章节名」和「按页定位」一起改掉。所以新增第三档：

```
mode = "exam_bank"
  配额：复用 section 的算法（按点、每点 ≤2 题）
  章节：固定「未标注」、section_idx = NULL（同 exam）
  定位：题目级（exam_question_id 直接给出，不需要按页找片段）
  薄弱节：不参与（留给 Q3）
```

实现上就是 `mode` 的分支从两档变三档，**不重写 `_plan_section_quotas`**。

---

## 6. 界面

- 文件详情：`by_question` 显示「已按题导入 12 题」；`by_page` 显示「按页导入，共 5 页」
- 试卷卡片的题：引用显示「第 3 题（第 2 问）」而不是「第 3 页」
- 未归类比例高时，在文件详情给一行提示

---

## 7. 迁移 028

1. 建 `exam_questions`
2. `knowledge_point_evidence`：`chunk_id` 改可空、加 `exam_question_id`、加 CHECK、加唯一约束
3. `files` 加 `exam_layout`
4. 全部 `to_regclass` / `information_schema` 守卫，可重复执行；新库走 `create_all`

**回滚**：`028_rollback.py` 删表删列（数据量小，不备份；试卷题可从原文重新切）。

---

## 8. 验收

| # | 用例 | 断言 |
|---|---|---|
| 1 | 4 份可切卷 | `exam_layout='by_question'`，题数与探针一致（3 大题 12 小问等） |
| 2 | 2 份不可切卷 | `exam_layout='by_page'`，出题行为与今天逐项相同 |
| 3 | 答案卷 | 判成答案卷，不建题；或答案配到对应题上（按顺序） |
| 4 | 分类 | 分类后该卷**每道题都能从「某个知识点」检索到**（未归类的除外）；重跑不产生新映射调用 |
| 5 | 出题（有课件） | 题目引用是「第 N 题」，且题干来自 `exam_questions` |
| 6 | 出题（无课件） | 整条回退按页，与现状一致 |
| 7 | 未归类告警 | 构造 3/12 未归类 → 触发 `exam_unclassified_high` |
| 8 | 证据唯一 | 同一 (点, 题) 只一条；`chunk_id` 与 `exam_question_id` 不会同时为空或同时非空 |
| 9 | 不回归 | 两套测试全绿（不写具体数字） |

---

## 9. 风险

| 风险 | 处置 |
|---|---|
| 切错（把答案当题） | 四道自校验 + 答案区标记；不过就 `by_page` |
| 分类输出被截断 | **不是风险**：`max_tokens=32000`、末尾强制只返回 JSON、截断单独记日志（`quiz_generation_service.py:15` 的既有约定）。历史上 1000 tokens 截断的事故已修 |
| 分类把题标错 | 只记录映射，不改题干；错标只影响"按点选题"，不影响题本身 |
| 试卷点全空（课件没覆盖） | 未归类告警 + 回退按页 |
| 大规模分类成本 | 按卷分批，一卷一次；`NOT EXISTS` 保证已标过的不再调 |

---

## 10. 不做

- 题库管理界面
- 图片入库（只在问答里接）
- 跨文件的题去重
- 题目的难度标注
