# P2 施工单：试卷变题库（知识点以课件为准）v5

> 2026-11-27。迁移 **028**。上游：P1 已完成（知识点在笔记本级）。
> 探针：`docs/probe-exam-split.md`；本单 §3.3 四道闸门另有**本轮实测**（`§3.3` 表右列）。
> v5 相对 v4：**去掉全部分数闸门**（用户裁定：只要能看到题就收，有没有分数不重要），闸门改成四条纯形状判据。

---

## 0. 一句话

**试卷不再自己造知识点**：每道题对齐笔记本里已有的知识点（闭集分类）；切不动的卷子退回按页，行为与今天相同。

**两条硬承诺**：

1. `_seed_file_points` 对 `source != "material"` 的早退**保持原样**（§5.4）
2. 不靠分数判断"是不是试卷"——`category` 是用户自选的；闸门只挡最明显的形状错误

---

## 1. 现状与目标

| | 现在 | P2 之后 |
|---|---|---|
| 试卷的知识点 | 每套卡按页现提炼（`mode="exam"`） | **不提炼**，指向课件的知识点 |
| 出题单元 | 页 | 题（`by_question`）/ 页（`by_page`） |
| 引用 | 「第 3 页」 | 「第 3 题（第 2 问）」 |
| 跨源关联 | 无 | 有（同一套点） |

---

## 2. 数据模型（迁移 028）

### 2.1 新表 `exam_questions`

```
id          uuid PK
file_id     uuid NOT NULL → files(id) ON DELETE CASCADE
number      smallint NOT NULL     -- 大题号 1,2,3
label       varchar(20) NOT NULL  -- 原始写法「三、」/「三.」
sub_number  smallint NOT NULL     -- 小问号；整大题无小问用 **0**（不用 NULL）
stem        text NOT NULL
answer      text NULL
page_from   smallint NOT NULL
page_to     smallint NOT NULL
created_at  timestamptz NOT NULL
UNIQUE (file_id, number, sub_number)
```

`sub_number` 用 0：PG 的 `UNIQUE` 里 NULL 互不相同，用 NULL 会让重解析产生双份题。

不建额外索引：唯一约束本身就是 `(file_id, number)` 的前缀。

### 2.2 新表 `exam_classifications`（"这卷在这个笔记本里标过了"）

```
notebook_id         uuid NOT NULL → notebooks(id) ON DELETE CASCADE
file_id             uuid NOT NULL → files(id) ON DELETE CASCADE
points_fingerprint  varchar(80) NOT NULL
classified_at       timestamptz NOT NULL
classified_count    smallint NOT NULL
unclassified_count  smallint NOT NULL
PRIMARY KEY (notebook_id, file_id)
```

**为什么不做成"靠证据行反推"**：`points` 为空的题没有证据行，`NOT EXISTS (证据)` 会让未归类比例高的卷子每次重发。

**为什么要 `points_fingerprint`**：

```
第一天：24 个点 → 6 份卷标完
第二周：又传课件 → 44 个点
  → 哨兵说"标过了"，新 20 个点永远标不到老题
  → §5.2 ② 按"有试卷证据"筛点，新点直接被滤掉
  → 新点永远出不了卷子题，不报错、没日志
```

指纹取法照 P1 先例（`notebook_knowledge_extractions.chunks_fingerprint` + `file_points_service` 的"指纹优先"）：本笔记本点集的 `count + max(created_at)` 短哈希。

### 2.3 `knowledge_point_evidence` 扩列

现有（`migrations/026:107-118`）：`chunk_id uuid NOT NULL`、`uq_..._point_chunk`、`ix_..._chunk`。

```sql
-- 0. 前置断言：脏行必须为 0（CHECK 会立刻全表校验，违例报 23514 并锁表挡住写）
--    SELECT count(*) FROM knowledge_point_evidence WHERE chunk_id IS NULL  → 必须 0

-- 1. 放松
ALTER TABLE knowledge_point_evidence ALTER COLUMN chunk_id DROP NOT NULL;

-- 2. 加列
ALTER TABLE knowledge_point_evidence
  ADD COLUMN IF NOT EXISTS exam_question_id uuid
    REFERENCES exam_questions(id) ON DELETE CASCADE;

-- 3. 恰好一个非空（PG 没有 ADD CONSTRAINT IF NOT EXISTS，用 DROP + ADD 做幂等）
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

**不要照抄 026 的 `to_regclass` 守卫**：它按表/索引名查，看不见约束；026 里那条 FK 守卫用的是 `DO $$ ... pg_constraint ... $$`，但 `WHERE conname = '...'` 没带 `conrelid`，照抄会误判别表同名约束。统一用 `DROP CONSTRAINT IF EXISTS` + `ADD`。

`(point_id, exam_question_id)` 的唯一约束对 `exam_question_id IS NULL` 的课件行不设防（NULLS DISTINCT）——它只保护题目行，符合预期。

### 2.4 `files` 加列

```
exam_layout  varchar(16) NULL   -- NULL / 'by_question' / 'by_page'
```

### 2.5 `quizzes` 加两列

```
exam_question_id       uuid NULL → exam_questions(id) ON DELETE SET NULL
source_question_label  varchar(20) NULL   -- 写时抄下的「第 3 题（第 2 问）」
```

**为什么除了 id 还要抄标签**：`source_pages` / `source_chunk_ids` 之所以是拷贝的 JSONB 而不是读时 join，就是为了让出处在来源消失后还显示得出来。`number` / `sub_number` 只在 `exam_questions` 里，`SET NULL` 之后就只剩「（未知）」。

UI 三级回退：`source_question_label` → join `exam_question_id` → `source_pages` 的页码。

### 2.6 `storage/models.py` 必须同步

`KnowledgePointEvidence.chunk_id` 现在是 `nullable=False`（`models.py:879-883`），也没有 CHECK 和第二条唯一约束。新库走 `create_all` 时：`chunk_id` NOT NULL → 第一次写题目证据 `23502`；没有 CHECK → 两列都空也能插；验收假绿。

要加：`nullable=True`、`exam_question_id` 列、`__table_args__` 里的 `CheckConstraint` / `UniqueConstraint`；另加 `ExamQuestion`、`ExamClassification` 两个类、`files.exam_layout`、`quizzes` 两列。

---

## 3. 解析（确定性规则，不调模型）

### 3.1 文档身份

```
答案卷（不建题）：
  题干为空的大题数 ≥ 2      ← 实测：9fe61c8f（纯答案卷）3 个大题题干全空
  或 页脚 n/m 缺失
试卷：其余
混合（题目与答案同文件）：遇「参考答案」「参考答案及评分标准」「解答：」切到答案区
```

**不用分数判断身份。**

### 3.2 切分

```
大题：^[一二三四五六七八九十]+\s*[、.．]
      -- 不要求带分数（a392aaa5 原卷没印分数）
小问：^[（(]\s*\d{1,2}\s*[）)]        ← 同行带正文
  或：^\d{1,2}\s*[.．]\s*$            ← 独占一行、题面在下一行（a392aaa5 的形状）
跨页：page_from/page_to 记区间，不切断
```

### 3.3 四道闸门（全部纯形状，**分数不进闸门**）

| # | 闸门 | 挡掉什么 | 不过时 | 本轮实测依据 |
|---|---|---|---|---|
| G1 | **2 ≤ 大题数 ≤ 10** | 空结构 / 目录型课件 | 整份 `by_page` | 真试卷 2–3（`6c4b6fb6`/`9942df26`/`9bdc5e8b`/`ca4a3926`=3、`a392aaa5`=2）；`0da9788b`=20；`ea38d6e8`/`344fda85`=0 |
| G2 | 题干为空的大题数 == 0 | 答案卷 | 整份 `by_page` | `9fe61c8f` 3 个大题题干全空 |
| G3 | 每个大题内小问号 1..n 连续、无重复 | 答案混排 | **只降级该大题** | `6c4b6fb6` 大题一序号不连续（探针 G4 同一判据） |
| G4 | 切出的题数 ≥ 2 | 单题/残页 | 整份 `by_page` | — |

**分数只记日志，不拦**：

```
exam_no_scores       整份没有分数（观察用：这类卷子多不多）
exam_score_mismatch  有分数但合计 ≠ 100（观察用：切漏了没有）
```

**已知挡不住的（如实记录，不加闸门）**：

```
82c04c92（127 页教科书）8 个大题、109 个小问，形状上真的像试卷
→ 任何不含分数的判据都挡不住
→ 依 category（用户上传时自选）；切出来的题在文件详情里可见、可删
→ 用户裁定：有效的输出只对有效的输入负责，不硬拦
```

### 3.4 答案配对

```
按**出现顺序**配对，不按编号
计数器**按大题重置**
条数守卫：该大题答案条数 == 题数 才逐条配；否则这一大题 answer 全留 NULL，记 exam_answer_mismatch
```

依据：`9942df26` 大题三答案是 `(1)(2)(2)(3)(4)`（5 题 5 条，重号吃掉位置）、`9fe61c8f` 的 `(3)` 出现两次。一旦某大题答案数 ≠ 题数，第 k 条之后全线右移，而 `answer` 可空、配错不报错。

---

## 4. 闭集分类（唯一的模型调用）

### 4.1 触发

```sql
SELECT q.id, q.file_id, q.number, q.sub_number, q.stem
  FROM exam_questions q
  JOIN files f ON f.id = q.file_id
 WHERE f.id = ANY(CAST(:file_ids AS uuid[]))
   AND f.exam_layout = 'by_question'
   AND NOT EXISTS (
         SELECT 1 FROM exam_classifications c
          WHERE c.notebook_id = :notebook_id
            AND c.file_id    = q.file_id
            AND c.points_fingerprint = :points_fingerprint)
 ORDER BY q.file_id, q.number, q.sub_number
```

两个要点：**带笔记本作用域**（一份卷挂在两本笔记本里各标各的）、**指纹变了也算没标**。

### 4.2 调用与写入

```
输入：该笔记本知识点（id + name）+ 该卷题干（number/sub、stem 前 80 字）
输出：{"mapping": [{"number":3,"sub":2,"points":[7,12]}, ...]}
约束：points 只能从给定 id 里选；选不出给空数组
```

**重标前必须先删旧映射**：`ON CONFLICT DO NOTHING` 只增不减，点集变化后重标会让同一道题挂上两份点。

```
事务内：
  DELETE FROM knowledge_point_evidence
   WHERE exam_question_id IN (SELECT id FROM exam_questions WHERE file_id=:f)
     AND point_id IN (SELECT id FROM notebook_knowledge_points WHERE notebook_id=:n)
  INSERT 新映射 ON CONFLICT DO NOTHING
  UPSERT exam_classifications（points_fingerprint / counts）
```

### 4.3 背压

```
并发：复用 file_points_service.EXTRACT_CONCURRENCY = 3 的进程级 Semaphore
预算：共用 worker 传进来的 _SOURCES_BUDGET_S（300s）绝对 deadline
超时/限流：接住 DeadlineExceeded 与 429 → 该卷不标，记 exam_classify_failed，本套继续
```

### 4.4 失败与告警

| 情况 | 处理 |
|---|---|
| 坏 JSON | 重试 1 次；仍失败则不标，记 `exam_classify_failed` |
| 某题 points 为空 | 允许（未归类） |
| 未归类比例 > 20% | 记 `exam_unclassified_high`，接口给前端提示 |
| 超时 / 429 | 不标，记 `exam_classify_failed`，本套照常出题 |

---

## 5. 出题改造

### 5.1 按文件分两条路径，各出 sources 再拼

```
by_question 文件 → 题目路径 → sources_a（§5.2）
by_page 文件 或 NULL → 页路径（现状 sample_exam_pages + mode="exam"）→ sources_b

count 按两边可用单元数比例分（每边至少 1），拼起来截到 count
```

两条路径各自独立调用、不互吞；页路径是今天的严格子集，所以"不会更差"仍成立，而且题库真生效。

### 5.2 题目路径

```
① 从笔记本级搬点进套卡表（只读、不调模型，见 §5.4）
② `_load_points` 取回，筛出"有试卷证据"的点
③ 按点分题：复用 `_plan_quiz_sources`（点优先，每点 ≤ MAX_QUIZZES_PER_POINT）
④ 每个点选一道**本套没用过**的题：
     NOT EXISTS (SELECT 1 FROM quizzes WHERE set_id=:set AND exam_question_id=:q)
   按 (number, sub_number) 升序取第一道
⑤ 证据 = 该题题干；写 quizzes.exam_question_id + source_question_label
```

**`sources[i]["knowledge_point"]` 必须是 `quiz_set_knowledge_points` 的行**：`_save_quiz` 用 `knowledge_point.get("id")` 写 `quizzes.knowledge_point_id`、用 `.get("file_id")` 写 `source_file_id`（`:2628-2632`）。直接传笔记本级的点会导致：`quizzes.knowledge_point_id` 全 NULL → `_point_usage`（`:2296-2316`）数不到 → "每点 ≤2 题"失效 → 重跑反复出同一个点；`_section_usage` 也看不见这些题；详情页对不上。**不报错，但功能缺一半。**

### 5.3 要改的代码点

| 位置 | 改什么 |
|---|---|
| `:1792-1807` | **按文件分派**（题目路径 / 页路径），两条路径各出 sources 再拼 |
| 新函数 `_prepare_from_questions` | 题目路径全部逻辑写在这里，**不进 `_prepare_from_units`** |
| `:1961` | 若坚持走 `_prepare_from_units`，早退必须在这里——`:1986` 只躲开提炼、躲不开**已经跑完的页配额**。推荐直接 `:1792` 分派 |
| `:2032` / `:2044` | **不是"改这两行"，而是"新函数里写"**（`_plan_quizzes_by_section` → `_plan_quiz_sources`、证据 → 题干）。写成"改这两行"会改出死分支 |
| `:1793` | `_exam_units` 只对 `by_page` 文件造页单元 |
| `:489-494` | `_render_topic_hint` 对 `past_exam` 固定写「第 N 页」，要按路径分支 |
| `_save_quiz` INSERT `:2662-2666` | 显式列清单要加 `exam_question_id` / `source_question_label`，否则永远 NULL |
| `_quiz_item` `quiz_set_service.py:1150-1174` | 现在不返回任何出处字段，要加 |
| `duplicate` `:1000-1023` | 只搬了 `source_chunk_ids` / `source_pages`，要加新两列 |

**最后三处一处都不能漏**，否则「引用显示第 3 题」没有任何一处能读到数据。

### 5.4 不放开 `_seed_file_points:1867`

**保持原样**：`if source != "material" or not file_ids: return`。

放开会怎样：`ensure_file_points` 不看 category（`file_points_service.py:504`、`_extract` 第一句就是 `_load_chunks(file_id)`，`:740`）。放开后每份试卷会被按批提炼、写进**同一个** `notebook_knowledge_points` 池子，证据是 `chunk_id` 形状：

- §0 的"试卷不再自己造知识点"当场破
- 试卷详情页会显示"已提炼 N 个考点"
- §5.2 ② 的筛法是"有试卷证据的点"，而试卷自造的点是**课件证据 + 试卷文件** → 用卷子的点给卷子的题分类，自己解释自己

**正确做法：题目路径内、分类之后的只读搬运**：

```sql
SELECT DISTINCT ON (p.id) p.id AS point_id, p.name AS point,
       c.file_id, c.page_number, c.section_idx, c.heading_path
  FROM notebook_knowledge_points p
  JOIN knowledge_point_evidence e ON e.point_id = p.id
  JOIN chunks c ON c.id = e.chunk_id            -- INNER JOIN 天然排除题目证据行
  JOIN files f  ON f.id = c.file_id AND f.category <> 'exam'
 WHERE p.notebook_id = :notebook_id
```

结果喂给现成的 `_save_points`。

### 5.5 回退

`by_page` / 切不动 / 无可选点 → 页路径（现状）。这条 P1 没动过，一行不改。

---

## 6. 界面

- 文件详情：`by_question` 显示「已按题导入 12 题」；`by_page` 显示「按页导入，共 5 页」
- 试卷卡片的题：引用显示 `source_question_label`（三级回退，见 §2.5）
- 未归类比例高：文件详情一行提示

---

## 7. 迁移 028 与回滚

迁移步骤见 §2.1–2.6。全部可重复执行：建表 `IF NOT EXISTS`、加约束 `DROP CONSTRAINT IF EXISTS` + `ADD`。

**回滚顺序**：

```sql
-- ① exam_questions 被 knowledge_point_evidence.exam_question_id 的外键指着，直接 DROP 报 2BP01
DROP TABLE IF EXISTS exam_questions CASCADE;

-- ② CASCADE 带走的是外键，不是列；列要显式删（连带带走 CHECK 与唯一约束）
ALTER TABLE knowledge_point_evidence DROP COLUMN IF EXISTS exam_question_id;

-- ③ 必须排在①之后：还有题目证据行（chunk_id IS NULL）时设 NOT NULL 会 23502
ALTER TABLE knowledge_point_evidence ALTER COLUMN chunk_id SET NOT NULL;

-- ④ 其余
DROP TABLE IF EXISTS exam_classifications;
ALTER TABLE files   DROP COLUMN IF EXISTS exam_layout;
ALTER TABLE quizzes DROP COLUMN IF EXISTS exam_question_id;
ALTER TABLE quizzes DROP COLUMN IF EXISTS source_question_label;
```

---

## 8. 验收

| # | 用例 | 断言 |
|---|---|---|
| 1 | 可切卷（fixture） | 两种写法各一份：`（1）` 同行带正文、`1.` 独占一行；**且至少一份不带分数**（`a392aaa5` 形状）。大题数/小问数/题干首句符合预期 |
| 2 | 目录型课件（20 大题） | 判 `by_page`（G1 上界挡住） |
| 3 | 空结构（0 大题） | 判 `by_page`（G1 下界挡住） |
| 4 | 答案卷 | 判 `by_page`、不建题（G2）；混合文件按「参考答案：」切开后答案按大题内顺序配 |
| 5 | G3 降级 | 某大题小问号重复 → **只该大题不建**，其他大题照建，整份仍 `by_question` |
| 6 | **教科书形状不拦** | 8 大题 109 小问的 fixture → **能切**（这是已知取舍，不是 bug）；题可见可删 |
| 7 | 分类 | 分类后该卷的题能**通过公开路径**（按点出题）出到；未归类 ≤ 2/12 |
| 8 | 出题（有课件） | 引用是「第 N 题」，`exam_question_id` 与 `source_question_label` 均非空，题干来自 `exam_questions` |
| 9 | 出题（无课件） | 页路径，与现状一致 |
| 10 | 未归类告警 | 3/12 未归类 → `exam_unclassified_high` |
| 11 | CHECK 生效 | 插两列都空 → 报错；插两列都有值 → 报错 |
| 12 | 二次分类不重发 | 同卷同笔记本、点集未变：第二次**不产生新的分类调用**，映射不变 |
| 13 | 点集变化重标 | 新增点后指纹变化 → 该卷重标；**旧映射被清**，同一题不会挂两份点 |
| 14 | 两本笔记本 | 同一卷在两本笔记本各标各的，A 不影响 B |
| 15 | 混合套卡 | 一份 `by_question` + 一份 `by_page` → **两边都出题**，引用与页码引用并存 |
| 16 | 迁移幂等 | 028 连跑两次无报错、不重复建 |
| 17 | 不回归 | 课件按节出题（A6）、试卷按页出题（E1/E2）两条真链路行为不变；全量测试全绿 |

---

## 9. 风险

| 风险 | 处置 |
|---|---|
| 切错（答案当题） | G2 + G3（G3 只降级该大题）+ 答案区标记 |
| 分类标错 | 只记映射、不改题干；错标只影响"按点选题" |
| 未归类比例高 | 告警 + 该点退回页路径 |
| 点集变化后静默漏 | `points_fingerprint` 触发重标（§2.2） |
| 分类打满预算 | 并发 3、共用 300s、超时该卷不标 |
| **教科书形状被当试卷** | **不拦**（用户裁定）。靠 `category` 用户自选；切出的题可见可删 |
| **真实限流器** | 不是 `max_tokens`（32000，截断单独记日志，已不是风险），而是 `_SOURCES_BUDGET_S = 300s`：一次出题能在预算内标完几卷，是要量的数 |

---

## 10. 不做

- 题库管理界面
- 图片入库（只在问答里接）
- 跨文件的题去重
- 题目难度标注
- 增量分类（只做"指纹变了全量重标"）
- **用分数判断"是不是试卷"**（用户裁定）
