# P2 施工单：试卷变题库（多模态切题 + 知识点以课件为准）v7

> 2026-11-27。迁移 **028**。上游：P1 已完成（知识点在笔记本级）。
> v7 相对 v6：上传后台切 + 出题兜底（切题幂等，不需要租约）；v6 相对 v5：**废掉全部正则与形状闸门**，切题改由多模态模型完成（用户裁定）。依据是本轮实测（§0.2）。

---

## 0. 一句话

**试卷不再自己造知识点**：每道题对齐笔记本里已有的知识点（闭集分类）；**切题交给多模态模型**（上传后后台切、出题时兜底），切不动的卷子退回按页。

### 0.1 两条硬承诺

1. `_seed_file_points` 对 `source != "material"` 的早退**保持原样**（§6.4）
2. **不用正则切题、不用分数或形状闸门**——质量参差的试卷（扫描件、格式错乱）统一交给视觉模型

### 0.2 本轮实测（这条决定了下面的所有参数）

| 配置 | 结果 |
|---|---|
| 合成简图 100dpi（15KB） | ✅ 877 思考 + 53 正文 |
| **真实试卷页 150dpi（152KB）** | ❌ **8000 token 全花在思考上，正文 0 字** |
| **真实试卷页 100dpi（88KB）** | ✅ **30.9s / 6134 token（5692 思考 + 442 正文）/ 输出合法 JSON** |

由此定死三条参数：

```
DPI = 100                  # 150 会让思考吃光预算
每页 max_tokens ≥ 8000     # reasoning 与正文共享预算
每页预算 120s              # 实测 31s，留三倍余量
```

真实输出（`9942df26` 第 1 页，截取）：

```json
{"questions":[{"number":1,"sub":1,
  "stem":"一、（15分）有如下右线性文法 G[S]:\nS→0S | 1A | ε\n...（1）请构造出与该文法等价的 DFA...",
  "answer":"(1) 7 分\n正确给出 DFA，得 7 分，只给出 NFA，得 5 分。..."}]}
```

它把题干、文法、答案都读对了。**已知缺陷**：第一道题的 `stem` 把大题题干与小问混在一起、`answer` 也塞进同一对象——靠 §4.3 的 prompt 收紧，不靠代码兜。

---

## 1. 前置：视觉模型配置（没有它 P2 不工作）

产品现在的 `llm/chat.py` **没有任何 image 代码**，默认模型 `glm-4-flash` 只能收文本。所以先补配置：

```
Settings.chat_vision_model: str = ""     # 空 = 视觉不可用
```

**用法**：`create_chat_client(model=settings.chat_vision_model)`（该函数已支持 model 覆盖，走 chat 端点那套 base_url/api_key）。

**能力探测**：进程启动时（或首次使用时）发一次极小图请求；失败则记 `exam_vision_unavailable` 并把 `chat_vision_model` 视为空。

**视觉不可用时**：试卷一律 `exam_layout='by_page'`，行为与今天完全一致，**不报错、不阻塞上传**。

已实测可用的两个端点（供配置参考，不写死进代码）：

| 端点 | 模型 | 结果 |
|---|---|---|
| 智谱官方 | `glm-4v-flash` | ✅ 识图正常 |
| tokenflux | `deepseek-flash` | ✅ 100dpi 下正常（8000 token 预算） |

---

## 2. 现状与目标

| | 现在 | P2 之后 |
|---|---|---|
| 试卷的知识点 | 每套卡按页现提炼（`mode="exam"`） | **不提炼**，指向课件的知识点 |
| 出题单元 | 页 | 题（`by_question`）/ 页（`by_page`） |
| 引用 | 「第 3 页」 | 「第 3 题（第 2 问）」 |
| 跨源关联 | 无 | 有（同一套点） |

---

## 3. 数据模型（迁移 028）

### 3.1 新表 `exam_questions`

```
id          uuid PK
file_id     uuid NOT NULL → files(id) ON DELETE CASCADE
number      smallint NOT NULL     -- 大题号（一→1）
label       varchar(20) NOT NULL  -- 原始写法「三、」/「三.」
sub_number  smallint NOT NULL     -- 小问号；整大题无小问用 **0**
stem        text NOT NULL
answer      text NULL
page_from   smallint NOT NULL
page_to     smallint NOT NULL
created_at  timestamptz NOT NULL
UNIQUE (file_id, number, sub_number)
```

`sub_number` 用 0 不用 NULL：`UNIQUE` 里 NULL 互不相同，用 NULL 会让重跑产生双份题。

不建额外索引：唯一约束本身就是 `(file_id, number)` 的前缀。

### 3.2 新表 `exam_page_extractions`（逐页切题的状态，可断点续跑）

```
file_id       uuid NOT NULL → files(id) ON DELETE CASCADE
page_number   smallint NOT NULL
status        varchar(16) NOT NULL   -- ok / empty / failed
page_role     varchar(16) NULL       -- questions / answers / mixed / other
retry_count   smallint NOT NULL DEFAULT 0
extracted_at  timestamptz NULL
error_message text
PRIMARY KEY (file_id, page_number)
```

**为什么逐页记状态**：一页 31 秒，四页 2 分钟。中途失败重跑时只补失败的那几页，不重切全卷。

### 3.3 新表 `exam_classifications`（"这卷在这个笔记本里标过了"）

```
notebook_id         uuid NOT NULL → notebooks(id) ON DELETE CASCADE
file_id             uuid NOT NULL → files(id) ON DELETE CASCADE
points_fingerprint  varchar(80) NOT NULL
classified_at       timestamptz NOT NULL
classified_count    smallint NOT NULL
unclassified_count  smallint NOT NULL
PRIMARY KEY (notebook_id, file_id)
```

指纹 = 本笔记本点集的 `count + max(created_at)` 短哈希。点集变了指纹就变，该卷重标（否则新点永远标不到老题）。

**不能靠证据行反推"标过没有"**：`points` 为空的题没有证据行，会让未归类比例高的卷子每次重发。

### 3.4 `knowledge_point_evidence` 扩列

现有（`migrations/026:107-118`）：`chunk_id uuid NOT NULL`、`uq_..._point_chunk`、`ix_..._chunk`。

```sql
-- 0. 前置断言：脏行必须为 0（CHECK 会立刻全表校验；违例报 23514 并锁表挡写）
--    SELECT count(*) FROM knowledge_point_evidence WHERE chunk_id IS NULL  → 必须 0

ALTER TABLE knowledge_point_evidence ALTER COLUMN chunk_id DROP NOT NULL;

ALTER TABLE knowledge_point_evidence
  ADD COLUMN IF NOT EXISTS exam_question_id uuid
    REFERENCES exam_questions(id) ON DELETE CASCADE;

ALTER TABLE knowledge_point_evidence
  DROP CONSTRAINT IF EXISTS ck_knowledge_point_evidence_one_target;
ALTER TABLE knowledge_point_evidence
  ADD CONSTRAINT ck_knowledge_point_evidence_one_target
  CHECK ((chunk_id IS NOT NULL) <> (exam_question_id IS NOT NULL));

ALTER TABLE knowledge_point_evidence
  DROP CONSTRAINT IF EXISTS uq_knowledge_point_evidence_point_question;
ALTER TABLE knowledge_point_evidence
  ADD CONSTRAINT uq_knowledge_point_evidence_point_question
  UNIQUE (point_id, exam_question_id);

CREATE INDEX IF NOT EXISTS ix_knowledge_point_evidence_question
  ON knowledge_point_evidence (exam_question_id);
```

**不要照抄 026 的 `to_regclass` 守卫**：它按表/索引名查，看不见约束；026 那条 FK 守卫的 `WHERE conname = '...'` 没带 `conrelid`，照抄会误判别表同名约束。统一用 `DROP CONSTRAINT IF EXISTS` + `ADD`。

### 3.5 `files` 加列

```
exam_layout  varchar(16) NULL   -- NULL / 'by_question' / 'by_page'
```

### 3.6 `quizzes` 加两列

```
exam_question_id       uuid NULL → exam_questions(id) ON DELETE SET NULL
source_question_label  varchar(20) NULL   -- 写时抄下的「第 3 题（第 2 问）」
```

**为什么要抄标签**：`source_pages` / `source_chunk_ids` 之所以是拷贝的 JSONB 而不是读时 join，就是为了让出处在来源消失后还显示得出来。`number` / `sub_number` 只在 `exam_questions` 里，`SET NULL` 之后只剩「（未知）」。

UI 三级回退：`source_question_label` → join `exam_question_id` → `source_pages` 的页码。

### 3.7 `storage/models.py` 必须同步

`KnowledgePointEvidence.chunk_id` 现在是 `nullable=False`（`models.py:879-883`），也没有 CHECK 和第二条唯一约束。新库走 `create_all` 时：`chunk_id` NOT NULL → 第一次写题目证据 `23502`；没有 CHECK → 两列都空也能插；验收假绿。

要加：`nullable=True`、`exam_question_id`、`__table_args__` 的 `CheckConstraint` / `UniqueConstraint`；另加 `ExamQuestion` / `ExamPageExtraction` / `ExamClassification` 三个类、`files.exam_layout`、`quizzes` 两列。

---

## 4. 切题（多模态，懒触发）

### 4.1 触发时机：上传后后台切 + 出题时兜底（v7 修订）

**先纠正 v6 的一个错**：v6 说"上传时切要新起一套租约"。查了代码，上传路径**根本没有租约可继承**——`services/file_service.py:82 upload()` 是同步执行完解析+向量化+写库，`api/files.py` 里没有 `BackgroundTasks` 也没有 `create_task`。所以"没有可继承"不等于"不能做"。

**而且切题压根不需要租约。** 租约防的是"两个执行者同时改同一份状态"，而切题是幂等的：

```
重切：先删该卷旧题再写        → 重复跑无害
崩了：exam_page_extractions 记着哪些页 ok → 只补失败页
并发：两个请求同时切          → 都删都写，最终一致（UNIQUE 保证不重复）
```

**幂等 + 逐页状态续跑，互相排斥的问题不存在。**

所以两条路并存：

```
① 上传成功后：asyncio.create_task(切题)     ← 不阻塞上传响应
     崩了 / 进程重启 → exam_layout 仍是 NULL，不影响任何东西

② 出题时：发现该卷 exam_layout IS NULL → 现场补切（UI 显示「正在整理试卷（2/4）」）
```

| 收益 | 说明 |
|---|---|
| 上传后台切 | 用户传完就能看到「已按题导入 12 题」 |
| 出题兜底 | 进程重启、任务被杀，最终一定能切成 |
| 幂等 | 两条路撞一起也不会出双份题 |
| 不需要新租约 | 只加一个 `create_task` + 异常落日志 |

**AGENTS.md 第 6 条是硬的**：`create_task` 必须挂 `add_done_callback` 或包 `try/except` 记 `logger.exception`，否则任务静默消失、日志里一个字都没有。这条要单独一条验收（§9 #18）。

**注意**：后台任务自己开 session（不能复用请求的 session，请求结束就关了）。

### 4.2 逐页切题

```
对每一页（只处理 status 不是 ok 的页）：
  ① 渲图：page.get_pixmap(dpi=100).tobytes("png")     ← 不受 S2 抽图影响，按需渲染
  ② 调视觉模型（§4.3 prompt）
  ③ 解析 JSON → 本页的 questions
  ④ 写 exam_page_extractions（status / page_role / retry_count）
并发：EXTRACT_CONCURRENCY = 3（复用 file_points_service 的进程级 Semaphore）
预算：每页 120s；整卷 300s
```

**为什么按需渲染而不是用 S2 的 `page_images`**：S2 只抽"判定为图"的对象，电子试卷常常没有图；而且它的过滤会丢掉重复背景。切题要的是**整页渲染**，与 S2 的目的不同。

### 4.3 prompt

```
这是一份中文试卷的第 {n} 页（共 {total} 页）。看图读字，输出 JSON：

{"page_role":"questions|answers|mixed|other",
 "questions":[{"number":1,"sub":1,"stem":"…","answer":null,"cross_page":false}]}

规则：
1. number = 大题号（一→1，二→2）；sub = 小问号；整大题没有小问时 sub=0
2. stem **只抄该小问自己的题干**，不要带大题标题、不要带上一小问的内容
3. 本页含「参考答案 / 评分标准 / 解答」区段时，把内容填进同题号的 answer；
   这些不是新题目
4. 跨页的题：本页只有半截时照抄本页可见部分，cross_page=true
5. 纯答案页返回 page_role="answers" 且 questions 为空
6. 没有题目就返回空数组。不要编造页面上没有的内容。只输出 JSON。
```

**已知缺陷与处置**：实测第一版 prompt 把大题题干混进了每个小问的 `stem`。规则 2 是为此加的；验收 §9 #1 要钉住"stem 不含大题标题"。

### 4.4 合并与落库

```
① 按页序收集所有 questions
② 同一 (number, sub) 出现在多页：
     cross_page=true 的那条与下一页同号片段拼接（页序），page_from/page_to 取区间
③ 建 UNIQUE 前的最后一道：同号重复但都 cross_page=false → 保留页序靠前的那条，
   记 exam_duplicate_question（可观测）
④ 一个事务内：删除该卷旧题（重切幂等）→ 插入新题 → 更新 files.exam_layout
⑤ 整卷 0 题 或 视觉不可用 → exam_layout='by_page'
```

**重切前必须先删**：`UNIQUE (file_id, number, sub_number)` 会让第二次切题直接撞。

### 4.5 失败处理

| 情况 | 处理 |
|---|---|
| 某页超时 / 429 | 该页 `failed`，`retry_count+1`；`>=2` 不再重试 |
| 某页输出坏 JSON | 重试 1 次；仍失败同上 |
| 整卷成功页 == 0 | `exam_layout='by_page'`，记 `exam_vision_failed`，本套照常出题 |
| 视觉不可用 | 全部 `by_page`，行为与今天一致 |

---

## 5. 闭集分类（第二个模型调用）

### 5.1 触发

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

### 5.2 调用与写入

```
输入：该笔记本知识点（id + name）+ 该卷题干（number/sub、stem 前 80 字）
输出：{"mapping": [{"number":3,"sub":2,"points":[7,12]}, ...]}
约束：points 只能从给定 id 里选；选不出给空数组
并发：Semaphore(3)；预算共用出题 worker 的 300s
```

**重标前先删旧映射**（`ON CONFLICT DO NOTHING` 只增不减，点集变化后会让一道题挂两份点）：

```
DELETE FROM knowledge_point_evidence
 WHERE exam_question_id IN (SELECT id FROM exam_questions WHERE file_id=:f)
   AND point_id IN (SELECT id FROM notebook_knowledge_points WHERE notebook_id=:n)
```

**这一段要抢笔记本级 advisory lock**（照 `file_points_service._store` 的先例 `pg_advisory_xact_lock(hashtext(notebook_id))`）：两个套卡并发给同一份卷分类会双花调用，删/插还可能和提炼的 GC 交错。

### 5.3 告警

| 情况 | 处理 |
|---|---|
| 坏 JSON | 重试 1 次；仍失败则不标，记 `exam_classify_failed` |
| 某题 points 空 | 允许（未归类） |
| 未归类 > 20% | 记 `exam_unclassified_high`，接口给前端提示 |

---

## 6. 出题改造

### 6.1 按文件分两条路径，各出 sources 再拼

```
by_question 文件 → 题目路径 → sources_a（§6.2）
by_page 文件 或 NULL → 页路径（现状 sample_exam_pages + mode="exam"）→ sources_b

count 按两边可用单元数比例分（每边至少 1），拼起来截到 count
```

两条路径各自独立调用、不互吞；页路径是今天的严格子集，所以"不会更差"仍成立。

### 6.2 题目路径

```
① 从笔记本级搬点进套卡表（只读、不调模型，见 §6.4）
② `_load_points` 取回，筛出"有试卷证据"的点
③ 按点分题：复用 `_plan_quiz_sources`（点优先，每点 ≤ MAX_QUIZZES_PER_POINT）
④ 每个点选一道**本套规划内还没用过**的题（**内存去重**，见下）
⑤ 证据 = 该题题干；写 quizzes.exam_question_id + source_question_label
```

**④ 必须内存去重，不能查 `quizzes`**：整个计划在 `prepare_quiz_sources` 里一次算完，`quizzes` 行是之后才一道一道插入的——规划期内 `NOT EXISTS (SELECT 1 FROM quizzes …)` **永远为真**，同一道题会被出两次。`quizzes` 只用于"补缺额重跑"那一半：

```
规划内：seen_question_ids 集合
补缺额（set 已有题）：额外排除 SELECT exam_question_id FROM quizzes WHERE set_id=:set
```

**`sources[i]["knowledge_point"]` 必须是 `quiz_set_knowledge_points` 的行**：`_save_quiz` 用 `knowledge_point.get("id")` 写 `quizzes.knowledge_point_id`、用 `.get("file_id")` 写 `source_file_id`（`:2628-2632`）。直接传笔记本级的点会导致：`knowledge_point_id` 全 NULL → `_point_usage`（`:2296-2316`）数不到 → "每点 ≤2 题"失效 → 重跑反复出同一个点。

### 6.3 要改的代码点

| 位置 | 改什么 |
|---|---|
| `:1792-1807` | **按文件分派**（题目路径 / 页路径），两条路径各出 sources 再拼 |
| 新函数 `_prepare_from_questions` | 题目路径全部逻辑写在这里，**不进 `_prepare_from_units`** |
| `:1961` | 若坚持走 `_prepare_from_units`，早退必须在这里——`:1986` 只躲开提炼、躲不开**已经跑完的页配额**。推荐直接 `:1792` 分派 |
| `:2032` / `:2044` | **不是"改这两行"，而是"新函数里写"**（`_plan_quizzes_by_section` → `_plan_quiz_sources`、证据 → 题干） |
| `:1793` | `_exam_units` 只对 `by_page` 文件造页单元 |
| `:489-494` | `_render_topic_hint` 对 `past_exam` 固定写「第 N 页」，要按路径分支 |
| `_save_quiz` INSERT `:2662-2666` | 显式列清单要加 `exam_question_id` / `source_question_label` |
| `_quiz_item` `quiz_set_service.py:1150-1174` | 现在不返回任何出处字段，要加 |
| `duplicate` `:1000-1023` | 只搬了 `source_chunk_ids` / `source_pages`，要加新两列 |

**最后三处一处都不能漏**，否则「引用显示第 3 题」没有任何一处能读到数据。

### 6.4 不放开 `_seed_file_points:1867`

**保持原样**：`if source != "material" or not file_ids: return`。

放开会怎样：`ensure_file_points` 不看 category（`file_points_service.py:504`、`_extract` 第一句就是 `_load_chunks(file_id)`，`:740`）。放开后每份试卷会被按批提炼、写进**同一个** `notebook_knowledge_points` 池子：

- §0 的"试卷不再自己造知识点"当场破
- §6.2 ② 的筛法是"有试卷证据的点"，而试卷自造的点是**课件证据 + 试卷文件** → 用卷子的点给卷子的题分类，自己解释自己

**正确做法：题目路径内、分类之后的只读搬运**：

```sql
SELECT DISTINCT ON (p.id) p.id AS point_id, p.name AS point,
       c.file_id, c.page_number, c.section_idx,
       COALESCE(NULLIF(btrim(c.heading_path), ''), '未标注') AS heading_path
  FROM notebook_knowledge_points p
  JOIN knowledge_point_evidence e ON e.point_id = p.id
  JOIN chunks c ON c.id = e.chunk_id            -- INNER JOIN 天然排除题目证据行
  JOIN files f  ON f.id = c.file_id AND f.category <> 'exam'
 WHERE p.notebook_id = :notebook_id
 ORDER BY p.id, c.chunk_index, c.id              -- 必须：否则"取哪一行"是实现相关的
```

两处不能省：`ORDER BY`（不然每次跑可能挑到不同证据行，`page`/`section_idx` 在两次运行之间漂移）、`chapter` 兜底（`quiz_set_knowledge_points.chapter` 是 NOT NULL，无结构 PDF 的 `heading_path` 是 NULL，不兜底写套卡 500）。

`DISTINCT ON (p.id)` 是**一个点一行**（不是 P1 的"一个 (点,文件) 一行"）——题目路径要前者，`source_file_id` 会写成某一份课件的 id，这是有意的。

### 6.5 回退

`by_page` / 切不动 / 无可选点 → 页路径（现状），一行不改。

---

## 7. 界面

- 文件详情：`by_question` 显示「已按题导入 12 题」；`by_page` 显示「按页导入，共 5 页」
- 出题卡片：检测到要现场切题时显示「正在整理试卷（2/4）」
- 试卷卡片的题：引用显示 `source_question_label`（三级回退，见 §3.6）
- 未归类比例高：文件详情一行提示

---

## 8. 迁移 028 与回滚

迁移步骤见 §3.1–3.7。全部可重复执行：建表 `IF NOT EXISTS`、加约束 `DROP CONSTRAINT IF EXISTS` + `ADD`。

**存量 6 份卷**：`exam_layout` 初始为 NULL，第一次出题时懒切。不需要一次性脚本。

**回滚顺序**：

```sql
-- ① exam_questions 被 knowledge_point_evidence.exam_question_id 指着，直接 DROP 报 2BP01
DROP TABLE IF EXISTS exam_questions CASCADE;

-- ② CASCADE 带走的是外键，不是列；列要显式删（连带带走 CHECK 与唯一约束）
ALTER TABLE knowledge_point_evidence DROP COLUMN IF EXISTS exam_question_id;

-- ③ 必须排在①之后：还有题目证据行（chunk_id IS NULL）时设 NOT NULL 会 23502
ALTER TABLE knowledge_point_evidence ALTER COLUMN chunk_id SET NOT NULL;

-- ④ 其余
DROP TABLE IF EXISTS exam_classifications;
DROP TABLE IF EXISTS exam_page_extractions;
ALTER TABLE files   DROP COLUMN IF EXISTS exam_layout;
ALTER TABLE quizzes DROP COLUMN IF EXISTS exam_question_id;
ALTER TABLE quizzes DROP COLUMN IF EXISTS source_question_label;
```

---

## 9. 验收

| # | 用例 | 断言 |
|---|---|---|
| 1 | 视觉切题（真页图 fixture） | 切出的题数 > 0；每道题 `stem` **不含大题标题**（实测缺陷，见 §4.3）；答案不为空 |
| 2 | 纯答案页 | `page_role='answers'`、`questions` 空；整卷若全空 → `by_page` |
| 3 | 跨页题 | 同一 (number, sub) 在两页出现且 `cross_page` → 合并成一条，`page_from`/`page_to` 是区间 |
| 4 | 逐页状态可续跑 | 人为让第 2 页失败 → 重跑只补第 2 页，1/3 页不产生新调用 |
| 5 | 重切幂等 | 同一卷切两次：题集合不变、不撞 `UNIQUE` |
| 6 | 视觉不可用 | `chat_vision_model` 为空 → 全部 `by_page`、上传与出题都不报错 |
| 7 | 分类 | 分类后该卷的题能**通过公开路径**（按点出题）出到；未归类 ≤ 2/12 |
| 8 | 出题（有课件） | 引用是「第 N 题」，`exam_question_id` 与 `source_question_label` 均非空，题干来自 `exam_questions` |
| 9 | 出题（无课件） | 页路径，与现状一致 |
| 10 | **规划内不重复** | 一套 5 题里不出现同一个 `exam_question_id` 两次（内存去重生效） |
| 11 | 未归类告警 | 3/12 未归类 → `exam_unclassified_high` |
| 12 | CHECK 生效 | 插两列都空 → 报错；插两列都有值 → 报错 |
| 13 | 二次分类不重发 | 同卷同笔记本、点集未变：第二次不产生新的分类调用 |
| 14 | 点集变化重标 | 新增点后指纹变化 → 重标；**旧映射被清**，同一题不挂两份点 |
| 15 | 两本笔记本 | 同一卷在两本笔记本各标各的，A 不影响 B |
| 16 | 迁移幂等 | 028 连跑两次无报错、不重复建 |
| 17 | 不回归 | 课件按节出题（A6）、试卷按页出题（E1/E2）两条真链路行为不变；全量测试全绿 |
| 18 | **后台任务异常落日志** | 让后台切题抛异常 → 日志里有 `logger.exception` 记录，不是静默消失（AGENTS.md 契约 6） |
| 19 | **两条路撞一起** | 上传后台切与出题补切同时跑同一卷 → 题集合一致、不撞 UNIQUE、不出现双份题 |

---

## 10. 风险

| 风险 | 处置 |
|---|---|
| 视觉调用把思考烧光、正文为空 | 实测参数：**dpi=100、max_tokens ≥ 8000**；空正文按 `failed` 处理并降级（§4.5） |
| 模型切错（把答案当题） | `page_role` + prompt 规则 3；坏 JSON 重试 1 次 |
| 30s/页 拖慢首套题 | 并发 3、整卷 300s 上限；超时的页跳过 |
| 视觉不可用 | 全部 `by_page`，行为与今天一致，不报错 |
| 后台任务崩了/进程重启 | 出题时兜底补切（§4.1）；异常必须落日志（契约 6） |
| 分类标错 | 只记映射、不改题干；错标只影响"按点选题" |
| 未归类比例高 | 告警 + 该点退回页路径 |
| 点集变化后静默漏 | `points_fingerprint` 触发重标（§3.3） |
| 分类打满预算 | 并发 3、共用 300s、超时该卷不标 |
| **真实限流器** | 不是 `max_tokens`（视觉给到 8000 即可），而是**出题 worker 的 `_SOURCES_BUDGET_S = 300s`**：切题 + 分类都要挤在这个预算里，一次出题能处理几卷是要量的数 |

---

## 11. 不做

- 正则切题（用户裁定：质量参差，一律交多模态）
- 分数/形状闸门
- 题库管理界面
- 图片入库（问答里的图片输入是另一单）
- 跨文件的题去重
- 题目难度标注
- 增量分类（只做"指纹变了全量重标"）
