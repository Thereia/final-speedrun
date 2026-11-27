# P2 施工单：试卷变题库（知识点以课件为准）v4

> 2026-11-27。迁移 **028**。上游：P1 已完成（知识点在笔记本级）。
> 探针：`docs/probe-exam-split.md`。v4 按三轮评审重写，主要修：不放开课件提炼入口、恢复探针的 G4 闸门、引用要写时抄下、按文件分两条路径。

---

## 0. 一句话

**试卷不再自己造知识点**：它的每道题对齐笔记本里已有的知识点（闭集分类）；切不动的卷子退回按页，行为与今天相同。

**这句话是硬承诺**：`_seed_file_points` 对 `source != "material"` 的早退**保持原样**（v4 修，理由见 §5.4）。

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

`sub_number` 用 0 的原因：PG 的 `UNIQUE` 里 NULL 互不相同，用 NULL 会让重解析产生双份题。

**不建额外索引**：唯一约束本身就是 `(file_id, number)` 的前缀。

### 2.2 新表 `exam_classifications`（"这卷在这个笔记本里标过了"）

```
notebook_id         uuid NOT NULL → notebooks(id) ON DELETE CASCADE
file_id             uuid NOT NULL → files(id) ON DELETE CASCADE
points_fingerprint  varchar(80) NOT NULL   -- v4 新增：标的时候笔记本点集的指纹
classified_at       timestamptz NOT NULL
classified_count    smallint NOT NULL
unclassified_count  smallint NOT NULL
PRIMARY KEY (notebook_id, file_id)
```

**为什么是"标过没有"的直接痕迹，而不是靠证据行反推**：`points` 为空的题没有证据行，用 `NOT EXISTS (证据)` 会让未归类比例高的卷子每次重发。

**为什么需要 `points_fingerprint`**（v4 修，评审点出的静默失效）：

```
第一天：24 个点 → 6 份卷标完
第二周：又传课件 → 44 个点
        → 哨兵说"标过了" → 新 20 个点永远标不到老题
        → §5.2 ① 按"有试卷证据"筛点，新点直接被滤掉
        → 新点永远出不了卷子题，不报错、没日志
```

指纹取法照 P1 的先例（`notebook_knowledge_extractions.chunks_fingerprint` + `file_points_service` 的"指纹优先"）：本笔记本点集的 `count + max(created_at)` 短哈希。

### 2.3 `knowledge_point_evidence` 扩列

现有（`migrations/026:107-118`）：`chunk_id uuid NOT NULL`、`uq_..._point_chunk`、`ix_..._chunk`。

```sql
-- 0. 前置断言：脏行必须为 0，否则 CHECK 会失败并锁表
--    SELECT count(*) WHERE chunk_id IS NULL  →  必须 0

-- 1. 放松
ALTER TABLE knowledge_point_evidence ALTER COLUMN chunk_id DROP NOT NULL;

-- 2. 加列
ALTER TABLE knowledge_point_evidence
  ADD COLUMN IF NOT EXISTS exam_question_id uuid
    REFERENCES exam_questions(id) ON DELETE CASCADE;

-- 3. 恰好一个非空（先 DROP 再 ADD，PG 没有 ADD CONSTRAINT IF NOT EXISTS）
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

### 2.4 `files` 加列

```
exam_layout  varchar(16) NULL   -- NULL / 'by_question' / 'by_page'
```

### 2.5 `quizzes` 加两列

```
exam_question_id       uuid NULL → exam_questions(id) ON DELETE SET NULL
source_question_label  varchar(20) NULL   -- 写时抄下的「第 3 题（第 2 问）」
```

**为什么除了 id 还要抄标签**（v4 修）：`source_pages` / `source_chunk_ids` 之所以是拷贝的 JSONB 而不是读时 join，就是为了让出处在来源消失后还显示得出来。`number` / `sub_number` 只在 `exam_questions` 里，`SET NULL` 之后就只剩「（未知）」。抄一份标签与既有口径一致。

UI 三级回退：`source_question_label` → join `exam_question_id` → `source_pages` 的页码。

### 2.6 `storage/models.py` 必须同步

`KnowledgePointEvidence.chunk_id` 现在是 `nullable=False`（`models.py:879-883`），也没有 CHECK 和第二条唯一约束。新库走 `create_all` 时：`chunk_id` NOT NULL → 第一次写题目证据 `23502`；没有 CHECK → 两列都空也能插；验收 #8 假绿。

models.py 要加：`nullable=True`、`exam_question_id` 列、`__table_args__` 里的 `CheckConstraint` 与 `UniqueConstraint`；另加 `ExamQuestion` / `ExamClassification` 两个类、`files.exam_layout`、`quizzes` 两列。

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

### 3.3 五道闸门（v4 恢复探针的 G4）

| # | 闸门 | 不过时 |
|---|---|---|
| G1 | 大题数 ≥ 2 | 整份 `by_page` |
| G2 | 分数合计 == 100（**整份都没有分数时跳过这条**） | 整份 `by_page` |
| G3 | 每道大题至少 1 个子问或 1 段题干 | 整份 `by_page` |
| G4 | **每个大题内的小问号 1..n 连续、无重复** | **只降级该大题**（它的题不建），其他大题照建 |
| G5 | 带分数的题数 / 总题数 ≥ 0.8（**无分数卷跳过**） | 整份 `by_page` |

**G4 是 v3 丢掉的、探针验过的那道**（`probe:85`、`probe:100`）：它挡的是 `6c4b6fb6` 大题一的 2 条假小问、`9fe61c8f` 大题三的重号。v3 用自造的比例闸门换掉了它，会让"答案区的文法产生式被切成小题"直接进题库。

**G2 与 G5 对无分数卷的豁免要一致**（v3 在这里自相矛盾）：`a392aaa5` 没有分数，G2 跳过、G5 跳过，否则它永远 `by_page`。

### 3.4 答案配对

```
按**出现顺序**配对，不按编号
计数器**按大题重置**
条数守卫：该大题答案条数 == 题数 才逐条配；
          否则这一大题 answer 全留 NULL，记 exam_answer_mismatch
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
            AND c.points_fingerprint = :points_fingerprint)   -- v4：指纹变了也算没标
 ORDER BY q.file_id, q.number, q.sub_number
```

### 4.2 调用与写入

```
输入：该笔记本知识点（id + name）+ 该卷题干（number/sub、stem 前 80 字）
输出：{"mapping": [{"number":3,"sub":2,"points":[7,12]}, ...]}
约束：points 只能从给定 id 里选；选不出给空数组
```

**重标前必须先删旧映射**（v4 修）：`ON CONFLICT DO NOTHING` 只增不减，点集变化后重标会让同一道题挂上两份点（旧的 + 新的）。

```
事务内：
  DELETE FROM knowledge_point_evidence
   WHERE exam_question_id IN (SELECT id FROM exam_questions WHERE file_id=:f)
     AND point_id IN (SELECT id FROM notebook_knowledge_points WHERE notebook_id=:n)
  INSERT 新映射 ON CONFLICT DO NOTHING
  UPSERT exam_classifications（含 points_fingerprint / classified_count / unclassified_count）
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

### 5.1 按文件分两条路径，各出 sources 再拼（v4 修）

```
by_question 文件 → 题目路径 → sources_a（§5.2）
by_page 文件 或 NULL → 页路径（现状 sample_exam_pages + mode="exam"）→ sources_b

count 按两边可用单元数比例分（每边至少 1），拼起来截到 count
```

**删掉 v3 的"整套退页"**：它的理由是"两套单元会互相吞"，而题目路径已经不进 `_plan_section_quotas`、根本不产生"单元"，理由随之一并失效。而且探针里 6 份有 2 份 `by_page`，用户多选两份卷子就整套退化，题库等于白做。

两条路径各自独立调用，不存在互吞；页路径是今天的严格子集，所以"不会更差"仍成立，而且题库真生效。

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

**④ 的查询必须写**（v4 补）：否则补缺额重跑会把同一道题再出一次。

**`sources[i]["knowledge_point"]` 必须是 `quiz_set_knowledge_points` 的行**（v4 补，评审点出的静默缺失）：`_save_quiz` 用 `knowledge_point.get("id")` 写 `quizzes.knowledge_point_id`、用 `.get("file_id")` 写 `source_file_id`（`:2628-2632`）。直接把笔记本级的点传进去，后果是：`quizzes.knowledge_point_id` 全 NULL → `_point_usage`（`:2296-2316`）数不到 → "每点 ≤2 题"失效 → 同一套卡重跑反复出同一个点；`_section_usage` 也看不见这些题；详情页对不上。**不报错，但功能缺一半。**

### 5.3 要改的代码点

| 位置 | 改什么 |
|---|---|
| `:1792-1807` | **按文件分派**（题目路径 / 页路径），两条路径各出 sources 再拼 |
| 新函数 `_prepare_from_questions` | 题目路径全部逻辑写在这里，**不进 `_prepare_from_units`** |
| `:1961` 之前 | 若坚持走 `_prepare_from_units`，早退必须在这里——`:1986` 只躲开提炼、躲不开**已经跑完的页配额**。推荐直接 `:1792` 分派，别进这个函数 |
| `:2032` / `:2044` | **不是"改这两行"，而是"新函数里写"**（`_plan_quizzes_by_section` → `_plan_quiz_sources`、证据 → 题干）。写成"改这两行"会改出死分支 |
| `:1793` | `_exam_units` 只对 `by_page` 文件造页单元 |
| `:489-494` | `_render_topic_hint` 对 `past_exam` 固定写「第 N 页」，要按路径分支 |
| `_save_quiz` INSERT `:2662-2666` | 显式列清单要加 `exam_question_id` / `source_question_label`，否则永远 NULL |
| `_quiz_item` `quiz_set_service.py:1150-1174` | 现在不返回任何出处字段，要加 |
| `duplicate` `:1000-1023` | 只搬了 `source_chunk_ids` / `source_pages`，要加新两列 |

**最后三处一处都不能漏**，否则 §6 的「引用显示第 3 题」没有任何一处能读到数据。

### 5.4 不放开 `_seed_file_points:1867`（v4 修，关键）

**保持原样**：`if source != "material" or not file_ids: return`。

**放开会怎样**：`ensure_file_points` 不看 category（`file_points_service.py:504`、`_extract` 第一句就是 `_load_chunks(file_id)`，`:740`）。放开后每份试卷会被按批提炼、写进**同一个** `notebook_knowledge_points` 池子，证据是 `chunk_id` 形状：

- §0 的"试卷不再自己造知识点"当场破
- 这些点与课件点不可区分，试卷详情页会显示"已提炼 N 个考点"
- §5.2 ② 的筛法是"有试卷证据的点"，而试卷自造的点是**课件证据 + 试卷文件** → 用卷子的点给卷子的题分类，自己解释自己

**正确做法：题目路径内、分类之后的只读搬运**（分类后才知道哪些点真用得上）：

```sql
SELECT DISTINCT ON (p.id) p.id AS point_id, p.name AS point,
       c.file_id, c.page_number, c.section_idx, c.heading_path
  FROM notebook_knowledge_points p
  JOIN knowledge_point_evidence e ON e.point_id = p.id
  JOIN chunks c ON c.id = e.chunk_id            -- INNER JOIN 天然排除题目证据行
  JOIN files f  ON f.id = c.file_id AND f.category <> 'exam'
 WHERE p.notebook_id = :notebook_id
```

结果喂给现成的 `_save_points`（`contributions()` 的返回形状正是它要的）。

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

**回滚顺序（v4 修，v3 的语句会报错）**：

```sql
-- ① exam_questions 上有 knowledge_point_evidence.exam_question_id 的外键在指它，
--    直接 DROP 会报 2BP01（dependent objects）
DROP TABLE IF EXISTS exam_questions CASCADE;

-- ② 被 CASCADE 带走的是外键，不是列；列要显式删（会连带带走 CHECK 与唯一约束）
ALTER TABLE knowledge_point_evidence DROP COLUMN IF EXISTS exam_question_id;

-- ③ 这一步必须排在①之后：还有题目证据行（chunk_id IS NULL）时设 NOT NULL 会 23502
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
| 1 | 可切卷（fixture） | 覆盖「`1.` 独占一行」的小问写法；大题数、小问数、题干首句与预期一致 |
| 2 | **负样本：课件形状** | 一页目录条目当大题、零分数 → **必须判 `by_page`**（这是 G5 安全阀唯一的测试） |
| 3 | 不可切卷 | `exam_layout='by_page'`，出题结果与今天逐项相同 |
| 4 | 答案卷 / 混合 | 判成答案卷不建题；混合按「参考答案：」切开、答案按大题内顺序配 |
| 5 | **G4 降级** | 某大题小问号重复 → **只该大题不建**，其他大题照建，整份仍 `by_question` |
| 6 | 分类 | 分类后该卷的题能**通过公开路径**（按点出题）出到；未归类 ≤ 2/12 |
| 7 | 出题（有课件） | 引用是「第 N 题」，`quizzes.exam_question_id` 非空、`source_question_label` 非空、题干来自 `exam_questions` |
| 8 | 出题（无课件） | 页路径，与现状一致 |
| 9 | 未归类告警 | 3/12 未归类 → `exam_unclassified_high` |
| 10 | CHECK 生效 | 插两列都空 → 报错；插两列都有值 → 报错 |
| 11 | 二次分类不重发 | 同一卷同一笔记本、点集未变：第二次**不产生新的分类调用**，映射不变 |
| 12 | **点集变化重标** | 新增点后指纹变化 → 该卷重标；重标后旧映射被清、同一题不会挂两份点 |
| 13 | 两本笔记本 | 同一卷在两本笔记本各标各的，A 不影响 B |
| 14 | **混合套卡** | 一份 `by_question` + 一份 `by_page` → **两边都出题**（题库生效），引用与页码引用并存 |
| 15 | 迁移幂等 | 028 连跑两次无报错、不重复建 |
| 16 | 不回归 | 课件按节出题（A6）、试卷按页出题（E1/E2）两条真链路行为不变；全量测试全绿 |

---

## 9. 风险

| 风险 | 处置 |
|---|---|
| 切错（答案当题） | 五道闸门（含 G4）+ 答案区标记；不过就 `by_page` |
| 分类标错 | 只记映射、不改题干；错标只影响"按点选题" |
| 未归类比例高 | 告警 + 该点退回页路径 |
| 点集变化后静默漏 | `points_fingerprint` 触发重标（§2.2） |
| 分类打满预算 | 并发 3、共用 300s、超时该卷不标 |
| **真实限流器** | 不是 `max_tokens`（32000，截断单独记日志，已不是风险），而是 `_SOURCES_BUDGET_S = 300s`：一次出题能在预算内标完几卷，是要量的数 |

---

## 10. 不做

- 题库管理界面
- 图片入库（只在问答里接）
- 跨文件的题去重
- 题目难度标注
- 增量分类（只做"指纹变了全量重标"，见 §2.2）
