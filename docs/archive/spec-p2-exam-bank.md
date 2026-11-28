# P2 施工单：试卷变题库（多模态切题 + 知识点以课件为准）v8

> 2026-11-27。迁移 **028**。上游：P1 已完成（知识点在笔记本级）。
> v8 按第四轮评审重写，修两处会静默丢数据的设计缺陷（逐页结果没落库、跨页合并会丢答案）。

---

## 0. 一句话

**试卷不再自己造知识点**：每道题对齐笔记本里已有的知识点（闭集分类）；**切题交给多模态模型**（上传后后台切、出题时兜底），切不动的卷子退回按页。

### 0.1 两条硬承诺

1. `_seed_file_points` 对 `source != "material"` 的早退**保持原样**（§6.4）
2. **不用正则切题、不用分数或形状闸门**——质量参差的试卷（扫描件、格式错乱）统一交给视觉模型

### 0.2 本轮实测（所有参数都来自这里）

| 配置 | 结果 |
|---|---|
| 合成简图 100dpi（15KB） | ✅ 877 思考 + 53 正文 |
| **真实试卷页 150dpi（152KB）** | ❌ **8000 token 全花在思考上，正文 0 字** |
| **真实试卷页 100dpi（88KB）** | ✅ **30.9s / 6134 token（5692 思考 + 442 正文）/ 输出合法 JSON** |

定死三条参数：

```
DPI = 100                  # 150 会让思考吃光预算
每页 max_tokens ≥ 8000     # reasoning 与正文共享预算
每页预算 120s              # 实测 31s，留三倍余量
```

并发 3 时：**4 页约 62 秒**（不是串行的 2 分钟）。

真实输出（`9942df26` 第 1 页）：模型把题干、文法、答案都读对了。**已知缺陷**：第一道题的 `stem` 把大题题干与小问混在一起、`answer` 也塞进同一对象——靠 §4.3 的 prompt 收紧，靠一次性 eval 脚本验，不进 CI。

---

## 1. 前置：视觉模型配置（只加配置，不改 ChatClient）

**先纠正 v6 的一句错话**：v6 写"`llm/chat.py` 没有任何 image 代码，所以要改客户端"。**不对**——`ChatClient.text` / `text_with_finish_reason` 是 `client.chat.completions.create(**payload)` 原样转发 `messages`，OpenAI 兼容的多模态 `content` 数组**现在就能发**。

**已实测**：`create_chat_client(model="glm-4v-flash")` 直接传 `content: [{type:text}, {type:image_url}]`，模型正确读出了图里的题目。**`llm/chat.py` 一行不用改。**

要加的只有一个设置：

```
Settings.chat_vision_model: str = ""     # 空 = 视觉不可用
```

调用点拼 content parts（属于调用点的边界，不该在 ChatClient 里加分支）。端点/base_url/api_key 沿用 chat 那套。

**能力探测**：首次使用时发一次极小图请求；失败则记 `exam_vision_unavailable`，`chat_vision_model` 视为空。

**视觉不可用时**：试卷一律 `exam_layout='by_page'`，行为与今天完全一致，不报错、不阻塞上传。

已实测可用的两个端点（供配置参考，不写进代码）：

| 端点 | 模型 | 结果 |
|---|---|---|
| 智谱官方 | `glm-4v-flash` | ✅ 识图正常 |
| tokenflux | `deepseek-flash` | ✅ 100dpi + 8000 token 预算下正常 |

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

### 3.2 新表 `exam_page_extractions`（逐页状态 **+ 逐页结果**）

```
file_id       uuid NOT NULL → files(id) ON DELETE CASCADE
page_number   smallint NOT NULL
status        varchar(16) NOT NULL    -- ok / empty / failed
page_role     varchar(16) NULL        -- questions / answers / mixed / other
questions     jsonb NULL              -- ★ 该页模型输出的原始 questions 数组
retry_count   smallint NOT NULL DEFAULT 0
extracted_at  timestamptz NULL
error_message text
PRIMARY KEY (file_id, page_number)
```

**`questions jsonb` 是必须的**（v8 修，评审点出的最重问题）：只有状态没有结果，"续跑"是假的——

```
后台切到第 3 页被杀 → 重启后只补 3、4 页
→ 1、2 页的题只存在死掉的进程内存里，没了
→ 最终题库只有后半卷，而且 exam_layout='by_question'
→ 不报错，静默半成品
```

存了原始输出之后，"续跑"才成立：重跑时跳过 `status='ok'` 的页，其余页补切，最后**从数据库读所有页的 questions 做合并**（不是从内存）。

**每页一个事务**：写完该页的 `questions` 立即提交。这样被杀时已完成的页不会丢。

### 3.3 新表 `exam_classifications`（"这卷在这个笔记本里标过了"）

```
notebook_id         uuid NOT NULL → notebooks(id) ON DELETE CASCADE
file_id             uuid NOT NULL → files(id) ON DELETE CASCADE
points_fingerprint  varchar(80) NOT NULL
questions_fingerprint varchar(80) NOT NULL   -- ★ v8 新增：题集指纹
classified_at       timestamptz NOT NULL
classified_count    smallint NOT NULL
unclassified_count  smallint NOT NULL
PRIMARY KEY (notebook_id, file_id)
```

**为什么需要 `questions_fingerprint`**（v8 修）：重切会删旧题、级联删掉映射行，但 `exam_classifications` 还在。指纹只看点集 → 点集没变 → 触发查询认为"已标过" → **新题永远不标** → §6.2 ② 筛"有试卷证据的点"得到空 → 题目路径静默退化成页路径。

题集指纹 = 该卷题的 `count + max(created_at)` 短哈希。两个指纹任一变化 → 重标。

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

**为什么要抄标签**：`source_pages` / `source_chunk_ids` 之所以是拷贝的 JSONB 而不是读时 join，就是为了让出处在来源消失后还显示得出来。`SET NULL` 之后 `number`/`sub_number` 就没了。

UI 三级回退：`source_question_label` → join `exam_question_id` → `source_pages` 的页码。

**`SET NULL` 的既有副作用是可接受的**：重切删旧题 → 历史题的引用变 NULL，但 label 是抄下来的，"引用第 3 题"不会变成"（未知）"。

### 3.7 `storage/models.py` 必须同步

`KnowledgePointEvidence.chunk_id` 现在是 `nullable=False`（`models.py:879-883`），也没有 CHECK 和第二条唯一约束。新库走 `create_all` 时：`chunk_id` NOT NULL → 第一次写题目证据 `23502`；没有 CHECK → 两列都空也能插；验收假绿。

要加：`nullable=True`、`exam_question_id`、`__table_args__` 的 `CheckConstraint` / `UniqueConstraint`；另加 `ExamQuestion` / `ExamPageExtraction` / `ExamClassification` 三个类、`files.exam_layout`、`quizzes` 两列。

---

## 4. 切题（多模态）

### 4.1 两条路并存：上传后台切 + 出题兜底

**切题不需要租约。** 租约防"两个执行者同时改同一状态"，而切题幂等：

```
重切：先删该卷旧题再写        → 重复跑无害
崩了：exam_page_extractions 逐页存结果 → 只补未完成的页
并发：两个请求同时切          → 都删都写，最终一致（UNIQUE 保证不重复）
```

```
① 上传成功后：asyncio.create_task(切题)     ← 不阻塞上传响应
② 出题时：发现 exam_layout IS NULL → 现场补切（UI 显示「正在整理试卷（2/4）」）
```

**四条必须写进代码的约束**：

| # | 约束 | 理由 |
|---|---|---|
| 1 | 任务对象存在**模块级 `set`** 里，完成后丢弃 | `asyncio` 对任务只持弱引用，没有别的引用可能跑到一半被 GC 回收（`quiz_generation_worker.py:619-621` 已经栽过一次） |
| 2 | `add_done_callback` 里用 `task.exception()` 取异常并 `logger.exception` | AGENTS.md 契约 6；不取 `exception()` 拿不到 |
| 3 | 后台任务**自己开 session** | 请求的 session 在响应结束时已关 |
| 4 | **页状态逐页提交、`exam_layout` 在最后一个事务里写** | 被取消时 layout 仍是 NULL → 出题兜底成立 |

**内容寻址去重的连带事实**（要写进注释）：`file_service.upload` 按 `(user, sha256, category)` 查重，命中就"不落盘、不解析"（`file_service.py:118-131`）。所以**重新上传同一份卷不会重切**——这也是 §8"存量 6 份懒切"成立的原因。

**懒切要限量**（v8 修）：6 份存量卷共 23 页，并发 3 × 31s ≈ **238s**，而 `_SOURCES_BUDGET_S = 300s` 还要留给分类和出题。

```
兜底每次最多切 2 份卷（约 8–12 页 ≈ 100–120s），其余本套按页出题，下次继续
上传后台切不受此限（不在出题预算里）
```

### 4.2 逐页切题

```
对每一页（只处理 status 不是 ok 的页）：
  ① 渲图：page.get_pixmap(dpi=100).tobytes("png")   ← 按需渲染，不用 S2 的 page_images
  ② 调视觉模型（§4.3 prompt，带上上一页末题的 number/sub）
  ③ 解析 JSON
  ④ **一个事务内**写 exam_page_extractions（status / page_role / questions / retry_count）
并发：EXTRACT_CONCURRENCY = 3（复用 file_points_service 的进程级 Semaphore）
预算：每页 120s；整卷 300s；懒切时整卷不超过剩余预算的一半
```

**为什么按需渲染**：S2 只抽"判定为图"的对象，电子试卷常常没有图；它的过滤还会丢重复背景。切题要的是整页渲染。

### 4.3 prompt

```
这是一份中文试卷的第 {n} 页（共 {total} 页）。看图读字，输出 JSON：

{"page_role":"questions|answers|mixed|other",
 "questions":[{"number":1,"sub":1,"stem":"…","answer":null,"cross_page":false}]}

上下文：上一页最后一道题是 number={prev_number}, sub={prev_sub}。

规则：
1. number = 大题号（一→1，二→2）；sub = 小问号；整大题无小问时 sub=0
2. **本页若从某个大题的中间开始，沿用上一页的 number，不要重新编号**
3. stem **只抄该小问自己的题干**，不要带大题标题、不要带上一小问的内容
4. 本页含「参考答案 / 评分标准 / 解答」区段时，把内容填进同题号的 answer；
   这些不是新题目
5. 跨页的题：本页只有半截时照抄本页可见部分，cross_page=true
6. 纯答案页返回 page_role="answers" 且 questions 为空
7. 没有题目就返回空数组。不要编造页面上没有的内容。只输出 JSON。
```

**规则 2 是 v8 新增**（评审点出）：跨页大题的编号现在是页内猜的。一页从大题中间开始时，模型会自己编号，撞上第 1 页的 `number=1` 就会被合并逻辑吞掉。这批语料侥幸 0 例（每份卷子的大题都从新页开头），换一批就撞。

**规则 3 是为实测缺陷加的**：第一版 prompt 把大题题干混进了每个小问的 `stem`。

### 4.4 合并与落库（v8 重写）

```
① 从数据库读该卷**所有页**的 questions（不是内存）
② 按 (number, sub) 分组
③ 同组有多条 → **字段级合并**：
     stem   = 页序第一个非空的
     answer = 按页序拼接（不同页各半条答案，都要留下）
     page_from / page_to = min / max
     label  = 页序第一个
④ answer-only 片段（本页只有答案、题干在别页）：并入同号题；
   找不到同号题 → **丢弃**（stem 是 NOT NULL，硬插会造出幽灵题），记 exam_orphan_answer
⑤ 同号重复但无法合并（都 cross_page=false 且都有 stem）→ 保留页序靠前，
   记 exam_duplicate_question（可观测）
⑥ **一个事务内**：
     删该卷旧题（重切幂等）
     插新题
     **删该卷的 exam_classifications**（v8 必改，见下）
     更新 files.exam_layout
```

**③ 必须字段级合并**（v8 修，评审点出）：v7 写"保留页序靠前的那条"，会丢掉 `9942df26` 大题三 (2) 的后半段答案——p3 是 `(2) 20 分`、p4 是 `(2) 10 分。`，两半同号。而**答案跨页同号正是探针唯一实测到的跨页形状**（12 个页边界里 4 个落在大题内部，全在答案段，没有切断题干）。

**⑥ 必须删 `exam_classifications`**（v8 修）：重切删旧题会级联删掉映射行，但令牌表还在，而指纹只看点集。不删的话，重切一次就把这份卷的题库**静默打死**——新题永远不标，题目路径退化成页路径，直到点集变化为止。

### 4.5 降级（v8 收紧）

| 情况 | 处理 |
|---|---|
| 某页超时 / 429 | 该页 `failed`，`retry_count+1`；`>=2` 不再重试 |
| 正文为 `None`（不是空串） | `ChatClient.text_with_finish_reason` 返回 `choice.message.content`，思考烧光预算时它是 **None** 而非 `""`。判空要写 `content is None or not content.strip()`，否则 `None.strip()` 直接 500 |
| 某页输出坏 JSON | 重试 1 次；仍失败同上 |
| **任何一页最终不是 `ok`** | **整卷 `by_page`**（v8 收紧） |
| 整卷 0 题 | `by_page`，记 `exam_vision_failed` |
| 视觉不可用 | 全部 `by_page`，行为与今天一致 |

**为什么"任何一页不是 ok 就整卷降级"**（v8 修）：v7 只在"成功页 == 0"时降级。于是 4 页里坏 1 页的卷子会带着**缺一个大题**的半成品进题库，而且 `exam_layout='by_question'`、不报错。

代价：一页失败就整卷退回按页。这与"质量参差的卷子也能收"不冲突——按页出题仍然能出，只是引用退到页码。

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
            AND c.points_fingerprint    = :points_fingerprint
            AND c.questions_fingerprint = :questions_fingerprint)
 ORDER BY q.file_id, q.number, q.sub_number
```

两个指纹任一变化即重标。

### 5.2 调用与写入

```
输入：该笔记本知识点（id + name）+ 该卷题干（number/sub、stem 前 80 字）
输出：{"mapping": [{"number":3,"sub":2,"points":[7,12]}, ...]}
约束：points 只能从给定 id 里选；选不出给空数组
并发：Semaphore(3)；预算共用出题 worker 的 300s
```

**重标前先删旧映射**（`ON CONFLICT DO NOTHING` 只增不减）：

```
DELETE FROM knowledge_point_evidence
 WHERE exam_question_id IN (SELECT id FROM exam_questions WHERE file_id=:f)
   AND point_id IN (SELECT id FROM notebook_knowledge_points WHERE notebook_id=:n)
```

**抢笔记本级 advisory lock**（照 `file_points_service._store` 的 `pg_advisory_xact_lock(hashtext(notebook_id))`）：两个套卡并发给同一份卷分类会双花调用，删/插还可能和提炼的 GC 交错。

**重切与分类的并发不是靠锁解决**（评审论证过）：重切一份卷可能跨多本笔记本，一把笔记本锁表达不了。正确解法是 §4.4 ⑥ 的"同事务删令牌"——幂等靠令牌一致，不靠锁。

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

### 6.2 题目路径

```
① 从笔记本级搬点进套卡表（只读、不调模型，见 §6.4）
② `_load_points` 取回，筛出"有试卷证据"的点
③ 按点分题：复用 `_plan_quiz_sources`（点优先，每点 ≤ MAX_QUIZZES_PER_POINT）
④ 每个点选一道**本套规划内还没用过**的题（内存去重）
⑤ 证据 = 该题题干；写 quizzes.exam_question_id + source_question_label
```

**④ 必须内存去重**：整个计划在 `prepare_quiz_sources` 里一次算完（worker `:386`），`quizzes` 行是之后一道一道插的（`:414-425`）。规划期内 `NOT EXISTS (SELECT 1 FROM quizzes …)` **永远为真**，同一道题会被出两次。

```
规划内：seen_question_ids 集合（循环前一次性初始化）
补缺额（set 已有题）：建 seen 时额外排除 SELECT exam_question_id FROM quizzes WHERE set_id=:set
```

### 6.3 要改的代码点（v8 补两处传参）

| 位置 | 改什么 |
|---|---|
| `:1792-1807` | **按文件分派**（题目路径 / 页路径），两条路径各出 sources 再拼 |
| 新函数 `_prepare_from_questions` | 题目路径全部逻辑写在这里，**不进 `_prepare_from_units`** |
| `:1961` | 若坚持走 `_prepare_from_units`，早退必须在这里（`:1986` 只躲开提炼、躲不开已跑完的页配额）。推荐 `:1792` 直接分派 |
| `:2032` / `:2044` | **不是"改这两行"，而是"新函数里写"** |
| `:1793` | `_exam_units` 只对 `by_page` 文件造页单元 |
| `:489-494` | `_render_topic_hint` 对 `past_exam` 固定写「第 N 页」，要按路径分支 |
| **`generate_quiz_with_verification` 签名 `:2322-2338`** | **加 `exam_question_id` / `source_question_label` 两个参数**（v8 补） |
| **worker 调用点 `:414-425`** | **从 `sources[index]` 把这两个值传下去**（v8 补） |
| `_save_quiz` INSERT `:2662-2666` | 显式列清单要加 `exam_question_id` / `source_question_label` |
| `_quiz_item` `quiz_set_service.py:1150-1174` | 现在不返回任何出处字段，要加 |
| `duplicate` `:1000-1023` | 只搬了 `source_chunk_ids` / `source_pages`，要加新两列 |

**中间三处传参缺一处，INSERT 里那两个字段就永远是 NULL**，§7 的引用读不出来。

**`sources[i]["knowledge_point"]` 必须是 `quiz_set_knowledge_points` 的行**：`_save_quiz` 用 `knowledge_point.get("id")` 写 `quizzes.knowledge_point_id`、用 `.get("file_id")` 写 `source_file_id`（`:2628-2632`）。直接传笔记本级的点会导致 `knowledge_point_id` 全 NULL → `_point_usage`（`:2296-2316`）数不到 → "每点 ≤2 题"失效。

### 6.4 不放开 `_seed_file_points:1867`

**保持原样**：`if source != "material" or not file_ids: return`。

放开会怎样：`ensure_file_points` 不看 category（`file_points_service.py:504`、`_extract` 第一句就是 `_load_chunks(file_id)`，`:740`）。放开后每份试卷会被按批提炼、写进**同一个** `notebook_knowledge_points` 池子 → §0 的"试卷不造点"当场破；而且 §6.2 ② 的筛法是"有试卷证据的点"，试卷自造的点是"课件证据 + 试卷文件" → 用卷子的点给卷子的题分类，自己解释自己。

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

两处不能省：`ORDER BY`（不然每次跑可能挑到不同证据行，`page`/`section_idx` 漂移）、`chapter` 兜底（`quiz_set_knowledge_points.chapter` 是 NOT NULL，无结构 PDF 的 `heading_path` 是 NULL，不兜底写套卡 500）。

`DISTINCT ON (p.id)` 是**一个点一行**（不是 P1 的"一个 (点,文件) 一行"）——题目路径要前者，`source_file_id` 会写成某份课件的 id，这是有意的。

### 6.5 回退

`by_page` / 切不动 / 无可选点 → 页路径（现状），一行不改。

---

## 7. 界面

- 文件详情：`by_question` 显示「已按题导入 12 题」；`by_page` 显示「按页导入，共 5 页」
- 出题卡片：检测到要现场切题时显示「正在整理试卷（2/4）」
- 试卷卡片的题：引用显示 `source_question_label`（三级回退）
- 未归类比例高：文件详情一行提示

---

## 8. 迁移 028 与回滚

迁移步骤见 §3.1–3.7。全部可重复执行：建表 `IF NOT EXISTS`、加约束 `DROP CONSTRAINT IF EXISTS` + `ADD`。

**存量 6 份卷**：`exam_layout` 初始 NULL，按 §4.1 两条路切（上传后台切不覆盖存量，靠出题兜底，每次最多 2 份）。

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

**测试与 eval 分开**：CI 里**不调真模型**（31s/次、非确定、要外网）。真实视觉质量放一次性 eval 脚本，结果贴 `docs/`。

**fixture 做法**（照仓库既有先例 `tests/fixtures/pdf-tagged-deck.pdf`）：把 `9942df26` 第 1 页在 100dpi 下渲成 PNG 存进 `tests/fixtures/exam-page-1.png`；模型调用用 `monkeypatch.setattr(module, "get_chat_client", lambda: stub)` 打桩，stub 返回 §0.2 那段真实输出（canned），断言**合并/归一化/落库**这些确定性的东西。

| # | 用例 | 断言 |
|---|---|---|
| 1 | 切题落库（canned 响应） | 从 fixture PNG 切出题，题数 > 0，`stem` 不含大题标题，`answer` 非空 |
| 2 | 纯答案页 | `page_role='answers'`、`questions` 空；整卷若全空 → `by_page` |
| 3 | **答案跨页同号** | `(2) 20 分` 在 p3、`(2) 10 分。` 在 p4 → 合并成一条，`answer` 含**两半**（v8 的字段级合并；这是探针唯一的真实跨页形状） |
| 4 | **续跑（真落库）** | 让第 2 页失败 → 重跑只补第 2 页（1/3 页不产生新调用）**且最终题库里有第 1、3 页的题**（不能只数调用） |
| 5 | **一页坏则整卷降级** | 4 页里第 2 页 `retry_count>=2` → `exam_layout='by_page'`（不是半成品进题库） |
| 6 | 重切幂等 + 令牌清空 | 同一卷切两次：题集合不变、不撞 UNIQUE、**`exam_classifications` 被清**（下次会重标） |
| 7 | 视觉不可用 | `chat_vision_model` 为空 → 全部 `by_page`、上传与出题都不报错 |
| 8 | 分类 | 分类后该卷的题能通过公开路径（按点出题）出到；未归类 ≤ 2/12 |
| 9 | 出题（有课件） | 引用是「第 N 题」，`exam_question_id` 与 `source_question_label` 均非空，题干来自 `exam_questions` |
| 10 | 出题（无课件） | 页路径，与现状一致 |
| 11 | **规划内不重复** | 一套 5 题里不出现同一个 `exam_question_id` 两次 |
| 12 | 未归类告警 | 3/12 未归类 → `exam_unclassified_high` |
| 13 | CHECK 生效 | 插两列都空 → 报错；插两列都有值 → 报错 |
| 14 | 二次分类不重发 | 同卷同笔记本、两个指纹都未变 → 第二次不产生新的分类调用 |
| 15 | 点集变化重标 | 新增点后指纹变化 → 重标；旧映射被清，同一题不挂两份点 |
| 16 | **题集变化重标** | 重切后 `questions_fingerprint` 变化 → 重标（不是"已标过"） |
| 17 | 两本笔记本 | 同一卷在两本笔记本各标各的，A 不影响 B |
| 18 | **后台任务异常落日志** | 让后台切题抛异常 → `logger.exception` 有记录；用 `add_done_callback` 时经 `task.exception()` 取（AGENTS.md 契约 6） |
| 19 | 两条路撞一起 | 后台切与出题补切同时跑同一卷 → 题集合一致、不撞 UNIQUE、不出双份题 |
| 20 | 懒切限量 | 一次出题遇到 6 份未切的卷 → 只切 2 份，其余本套按页，不超 300s |
| 21 | 迁移幂等 | 028 连跑两次无报错、不重复建 |
| 22 | 不回归 | 课件按节出题（A6）、试卷按页出题（E1/E2）两条真链路行为不变；全量测试全绿 |

---

## 10. 风险

| 风险 | 处置 |
|---|---|
| 视觉调用把思考烧光、正文为空 | 实测参数：**dpi=100、max_tokens ≥ 8000**；空正文按 `failed` 处理并整卷降级（§4.5） |
| 半卷题库（页结果没落库） | `exam_page_extractions.questions` 逐页提交（§3.2） |
| 一页坏就带缺题进库 | 任何一页不是 `ok` → 整卷 `by_page`（§4.5） |
| 跨页答案被丢 | 字段级合并、`answer` 按页序拼接（§4.4 ③） |
| 重切把题库静默打死 | 同事务删 `exam_classifications` + `questions_fingerprint`（§3.3、§4.4 ⑥） |
| 后台任务被 GC / 异常静默 | 模块级强引用集合 + `task.exception()` 落日志（§4.1） |
| 懒切顶满 300s | 每次最多 2 份卷（§4.1） |
| 分类标错 | 只记映射、不改题干 |
| 未归类比例高 | 告警 + 该点退回页路径 |
| **真实限流器** | 不是 `max_tokens`，而是出题 worker 的 `_SOURCES_BUDGET_S = 300s`：切题 + 分类都要挤在里面，一次出题能处理几卷是要量的数 |

---

## 11. 不做

- 正则切题（用户裁定：质量参差，一律交多模态）
- 分数/形状闸门
- 题库管理界面
- 图片入库（问答里的图片输入是另一单）
- 跨文件的题去重
- 题目难度标注
- 增量分类（只做"任一指纹变化 → 全量重标"）
- 改 `llm/chat.py`（messages 原样透传，只要在调用点拼 content parts）
