# Q1 施工单：出题链路重设

> 2026-11-28。状态：**草案，待评审**（评审点见 §11）。
> 上游：`docs/interface-chunks-to-quiz.md`（S/Q 字段约定）、`docs/quiz-gen-from-materials.md`（现出题设计）、`docs/research-quiz-generation.md`（同类产品调研）、`docs/archive/spec-s1-structured-chunking.md`（已落地的结构列）。
> 并行关系：与 S 线（S2 抽图 / S3 PDF 结构 / S4 老数据重切）**并行开发**。本单只读 `chunks.section_idx` / `heading_path` / `page_number` 与 `files.structure_source`，不碰 `parsers/`、`ingestion.py`、`Chunk` / `DocumentFile`。
> 行号都按当前 HEAD（`STATUS.md` 里 385 / 164 两套全绿那一版）。

---

## 0. 一句话

**出题的选题单位从「抽样片段」换成「文档里的节」；重复题重问一次；试卷也接自己的资料；难度不再假装被校验过；题干和选项必须能被判分。**

这五件事合起来只改 `quiz_generation_service.py`、`quiz_set_service.py` 的读取、`quiz_generation_worker.py` 的资料准备与单题循环，加一条迁移（022），不改判分、不扩题型。

---

## 1. 现状盘点

### 1.1 一次出题现在怎么走

```
POST /api/quiz-sets              api/quiz_sets.py:186  校验 file_ids → 落盘 → schedule
worker _pipeline                 :280   认领 → _run_pipeline
_run_pipeline                    :322   free_slots → _prepare_sources → 逐空位出题 → finish
_prepare_sources                 :514   source != material → 直接 None（凭常识出题）
prepare_quiz_sources             :956   sample_chunks → 提炼知识点 → 落库 → 排计划
sample_chunks                    :868   每文件按页码分 5 段，每段取 1 块
_extract_knowledge_points        :1072  一次 LLM 调用，_render_extraction_prompt:400
_normalize_points                :492   fragment 编号 → chunk，每 (文件,页) 最多 2 个点
_plan_quiz_sources               :577   轮流出题，同一知识点最多 2 题
generate_quiz_with_verification  :1191  外层 3 次：生成 → GLM 判难度 → 不符重做 → 落库
_verify_difficulty_by_glm        :1414  glm-4 官方端点，回一个单词，60s 预算
_save_quiz                       :1461  先按 (set_id, question) 原文查重，命中返已有行；再带租约插 slot
```

（第 1 行在 `api/quiz_sets.py`，第 2–3 行在 `workers/quiz_generation_worker.py`，其余都在 `services/quiz_generation_service.py`。）

### 1.2 五个必须修的现状

| # | 现状 | 位置 | 后果 |
|---|---|---|---|
| 1 | 抽样按**页码**分层，与文档讲了什么无关 | `sample_chunks:868`（`DISTINCT ON (file_id, segment)`，`embedding IS NOT NULL`） | 位置均匀 ≠ 概念均匀：一段 3 页 1 个概念、另一段 3 页 4 个概念，权重一样 |
| 2 | 知识点到题的分配只看「这个点出了几题」 | `_plan_quiz_sources:577` | 题目可能全落在前两节；S1 已经给出 `section_idx`，但 SQL 一个字段都没取 |
| 3 | 撞重复时 `_save_quiz` **返回已有那一题的行** | `:1592-1611`；调用方 `:1320` 只在返 `None` 时跳过 | 槽位空着、`generated` 却 +1、`failed_count` 不增 → 卡片 `partial` 且没有任何原因 |
| 4 | 试卷走 `_prepare_sources` 的 `source != "material"` 早退 | `:522` | `evidence=None` → `_render_topic_hint:353` 落到 `_DEFAULT_TOPIC="数据库系统"`：拿试卷出的题和试卷无关 |
| 5 | 难度是「让模型按档出 + 另一个模型判」 | `:1285-1306` + `:1414` | 调研已证 LLM 自评难度不可靠；实测 `medium` 1/2 被判不符后整题丢弃（`STATUS.md:69`） |

**另外一条只有真链路能看见的缺陷（属 Q1-5）**：判分是「小写全等」（`quiz_submission_service.py:119`），而 `_QUIZ_EXAMPLE_BLOCK:105` 给的示例里 `correct_answer` 是裸文本、`options` 带 `A) ` 前缀，前端提交的是选项原文（`QuizSetQuestion.vue:115`）。模型照抄示例时，**学生选对也判错**。

### 1.3 顺手查出、本单不修的（各一行）

- `validate_file_ids:765-767` 与 `QuizGenerateDialog.vue:74-86` 的注释都说「试卷不切块、`chunk_count` 恒为 0」：**错的**。`ingest():122-174` 对 exam 也写 `chunks`（一页一行、`embedding` NULL），`storage/queries.chunk_count_sql` 数的是行数，所以试卷的 `chunk_count` 是页数。行为上无害（exam 不查向量），但设计文档写错了，而 Q1-3 正好靠「试卷有页」这件事。
- `_point_usage:1165` 与 `_load_points:1105` 各查一次库、`_save_points:1136` 逐行 `session.add`：题数上限 50、点数上限 ~100，不值得优化，不动。

---

## 2. Q1-1 按节分题（核心）

### 2.1 数据从哪来

一条只读 SQL，新增 `QuizGenerationService.list_sections()`：

```sql
SELECT c.file_id,
       c.section_idx,
       MIN(c.heading_path) AS heading_path,
       COUNT(*)            AS chunk_count,
       SUM(char_length(c.content)) AS char_total,
       MIN(c.chunk_index)  AS first_index
  FROM chunks c
 WHERE c.file_id = ANY(CAST(:file_ids AS uuid[]))
   AND c.section_idx IS NOT NULL
 GROUP BY c.file_id, c.section_idx
```

- 返回 0 行 = 这批资料没有节 → **退回现状路径，一行不改**（§2.4）。
- `ORDER BY` 不在 SQL 里做多文件排序：`file_id` 的字典序会把用户勾选顺序打乱。SQL 按 `(file_id, section_idx)` 排，Python 再按 `file_ids` 的给定顺序重排（与 `validate_file_ids:801` 保持同一口径）。
- **不过滤 `embedding`**。节是结构，与有没有向量无关；加了这个条件，一份正在回填向量的文件会「少几节能出题」，而用户看不到原因。`sample_chunks:903` 那个条件保留在退回路径里不动。

一节内的证据由新增 `sample_section_chunks(units)` 取，一条 SQL：

```sql
WITH picked AS (
  SELECT c.*, ROW_NUMBER() OVER (PARTITION BY c.file_id, c.section_idx
                                 ORDER BY c.chunk_index) AS rn,
         COUNT(*) OVER (PARTITION BY c.file_id, c.section_idx) AS total
    FROM chunks c
   WHERE c.file_id = ANY(CAST(:file_ids AS uuid[]))
     AND (c.file_id, c.section_idx) IN (...选中单元...)
)
SELECT chunk_id, file_id, section_idx, heading_path, page_number, chunk_index, content
  FROM picked
 WHERE rn = 1 OR rn = GREATEST(1, (total + 1) / 2)
 ORDER BY file_id, section_idx, rn
```

每节 2 段：首段 + 中间段（`EVIDENCE_PER_SECTION = 2`，与 `EVIDENCE_PER_POINT:207` 同值但不是同一条规则）。节内只有 1 段时就是那 1 段。

**为什么不是「在 `sample_chunks` 里加一个 `by_section` 模式」**：那条 SQL 已经有 `min_page/max_page/rn/total/segment` 五层 CTE，再加一个分支，退回路径的行为就能被一次改动碰到；而退回路径是终态（永远有没结构的资料），不是临时兼容。

### 2.2 分配规则

新增纯函数 `_plan_section_quotas(sections, count, used_sections)`：输入节清单、本次要出几题、每节已出几题；输出 `[{file_id, section_idx, heading_path, quota}]`，`sum(quota) <= count`。

| 情况 | 规则 | 理由 |
|---|---|---|
| 多文件（F 份，题数 N ≥ F） | 先给**每份文件 1 节**（按请求顺序取该文件第一节），余下 N−F 题在剩下的节上分 | 勾了 3 份资料、题目全来自第 1 份 = 等于没勾 |
| 节数 S ≥ 剩余题数 M | 等距取：文档序第 `floor(k*S/M)` 节，k = 0..M−1 | 「取前 M 节」等于把题挤在开头，`sample_chunks` 就是为了修这个才分层的 |
| S < N | 第一轮每节 1 题；余下按 `char_total` 降序补第 2 题 | 长节概念密度高，多给一题比给短节划算（位置均匀才需要修正，密度也要） |
| 每节上限 | `MAX_QUIZZES_PER_SECTION = 2`（新常量） | 与「一题一点、同点最多 2 题」（`quiz-gen-from-materials.md` §8 已定）对齐；一节最多吐 2 个点（`POINTS_PER_EXCERPT`），不设上限会出到 4 题 |
| `N > 2S` | 只出 `2S` 道，worker 按现状落 `partial` 并写清原因 | 不硬造：`quiz-gen-from-materials.md` §8 已定「知识点不够就少出题」 |
| 补缺额（重跑 / 自动重试） | 配额用**已出题数**重算：到达 2 题的节不再入选，只出过 1 题的节仍有资格 | 否则第二次跑又把前 N 节填满，后面的节永远没题 |

`used_sections` 由新增 `_section_usage(set_id)` 给出，一条 SQL：

```sql
SELECT kp.file_id, kp.section_idx, COUNT(*) AS used
  FROM quizzes q JOIN quiz_set_knowledge_points kp ON kp.id = q.knowledge_point_id
 WHERE q.set_id = :set_id AND kp.section_idx IS NOT NULL
 GROUP BY 1, 2
```

然后 `_plan_quizzes_by_section(points, quotas, used)` 把「节配额」摊成具体的题计划：

```
for unit in quotas（文档序）:
    own ← 该节的知识点（按提炼顺序）
    if own 为空: 该节作废（少出题，记 quiz_section_without_points）
    k ← 0
    while 已配题数 < unit.quota:
        point ← own[k % len(own)]
        if used[point] < MAX_QUIZZES_PER_POINT: 选中它，used[point] += 1
        else 换下一个点；一轮都满则跳出
        k += 1
```

**为什么不是让 `_plan_quiz_sources:577` 同时支持两种排法**：它的签名要多两个可选参数、内部两条排序规则交错，回滚时要把退回路径的行为跟着一起验。新增一个只服务结构路径的纯函数，退回路径继续用原来那个，两者都能单独测。

### 2.3 提炼环节怎么配合

`prepare_quiz_sources:956` 的流程改成：

```
1. units = list_sections(file_ids)            # 有节
   └ 空 → 走 §2.4 退回路径，以下不执行
2. used_sections = _section_usage(set_id)
3. quotas = _plan_section_quotas(sections, count, used_sections)
4. chunks = sample_section_chunks(quotas)     # 只取入选节的片段
5. have = _points_by_section(set_id)          # 已有知识点的 (file_id, section_idx) 集合
6. 只对 have 里缺的节调 _extract_knowledge_points 并 _save_points
7. plan = _plan_quizzes_by_section(_load_points, quotas, _point_usage)
8. sources[i] = {knowledge_point, evidence: 该节的 2 段}
```

第 6 步是这次改动的关键顺序：**先选节、再提炼**。今天的顺序是先提炼全部样本、再分题，代价是「提炼范围 = 抽样范围」，与「这套要考哪几节」无关。反过来之后，提炼输入的大小随**题数**走（N ≤ 50、实际 5–10 段），不随节数走（S 可能 50+），prompt 不会爆。

同一张卡重跑时第 6 步只补缺口（`_points_by_section` 复用），保持 `quiz-gen-from-materials.md` 里「一张卡只提炼一次」的经济性。

### 2.4 没有 `section_idx` 时怎么退

**完全保持现状**：`sample_chunks` → `_extract_knowledge_points` → `_plan_quiz_sources`，一条语句都不改。

这也是当前存量数据的**唯一路径**：现有 PDF 全部 `section_idx = NULL`（`pdf_parser.parse:86-96` 固定 `structure_source=SOURCE_NONE`），S3 之前只有 S1 之后新上传的 DOCX / MD / TXT 有节。

**为什么不顺手把退回路径也改成按 `page_number` 分节**：`sample_chunks` 已经按页分层了，再包一层「页 = 节」只是换名字；而它会把 `_plan_quiz_sources` 与 `_plan_quizzes_by_section` 的边界搅在一起，回滚时说不清哪一半是新的。

### 2.5 `chapter` 直接用 `heading_path`

- 结构路径：`chapter = heading_path`（服务端从 chunk 行取，超 200 字截断）；`heading_path` 为 NULL 而 `section_idx` 有值时填「未标注」——按 `interface-chunks-to-quiz.md` §2 的字面约定，不自己编。
- 提炼 prompt 里**删掉「chapter」这项输出**（`_EXTRACTION_PROMPT_TEMPLATE:123-137` 的约束 3 与 JSON 示例里的 `chapter` 键），`_normalize_points:544` 在结构路径不再读模型给的 chapter。
- 退回路径：**保留**模型给的 chapter（现状）。接口文档那句「不再让模型猜」讲的是有 `heading_path` 的块；退回路径没有 heading_path 可用，模型给的章节名今天是有意义的（`STATUS.md` 真链路实测：9 个知识点的章节名像样），删掉是净损失。这一条列入 §11 待评审。

**为什么不是「取 heading_path 的最后一段当 chapter」**：`第3章 词法分析 > 3.1 词法分析程序` 里，最后一段在 56 个二级标题的课件上常常是同一个词，而完整路径能让人看出它属于哪一章。UI 一行显示得下。

### 2.6 知识点表跟着变

`quiz_set_knowledge_points` 加一列 `section_idx INTEGER NULL`（迁移 022），落库时从 chunk 行写入。`page` / `chapter` / `point` 语义不变。

**为什么不用 `quizzes.source_chunk_ids` 反查节**：S4 重切是「一个文件一个事务 DELETE + INSERT」，chunk id 会全换；靠它反查节，重切之后补缺额就算不出「这一节已经出过几题」，而知识点表是**故意反规范化**的（`quiz-gen-from-materials.md` §3.3 已定：只存提炼结果，派生值读时算）。`section_idx` 是标签不是外键：S4 之后它可能指向「第 3 节现在是别的内容」，但不会崩、不会丢行。

同时 `quiz_set_service._knowledge_points:1114` 的 SELECT 与 `api/quiz_sets.py:140 QuizSetKnowledgePointItem` 加 `section_idx: int | None`（前端要不要显示「第 N 节」是 §11 待评审，不加字段就等于不给前端选择）。

---

## 3. Q1-2 重复题重问一次

### 3.1 现状的准确形状

模型对两个槽位出同一道题时：

1. `_save_quiz:1592` 按 `(set_id, question)` 原文相等查重，命中
2. `:1611` `return _quiz_row(existing)` —— 返回的是**另一道题**的行
3. `generate_quiz_with_verification:1320` 只在返 `None` 时当「撞槽」，所以这里走 `:1328 quiz_persisted`，把别人的行当自己的成功
4. worker `:447 generated += 1`、`:451 asked.append(question)`，但那个 slot 仍然空着
5. 收尾 `finish` 按 `COUNT(quizzes)` 判，`0 < x < requested` → `partial`

所以「槽位留空」不是返回 `None` 造成的，是**返回已有行**造成的；同时 `failed_count` 不增，卡片上没有任何原因。

### 3.2 改法

**新增异常** `DuplicateQuizError(Exception)`，带 `question`（这次模型出的题干）与 `existing_id`。

**`_save_quiz:1461`**：命中查重时改为 `raise DuplicateQuizError(...)`（替换 `:1603-1611` 的 `return _quiz_row(existing)`）。
> 为什么不是继续返回已有行：调用方无法区分「插进去了」与「重复了」，而这两件事的下一步动作相反（一个收工、一个重问），合并成一个返回值就是把这个判断藏进调用方的猜。

**`generate_quiz_with_verification:1191`**：加两个入参 `blocked_question: str | None = None`、`duplicate_retries: int = 1`；异常处理顺序固定为

```python
except DuplicateQuizError:      # 必须排在最前
except (NotFoundException, LeaseLost):
except Exception:
```

`except DuplicateQuizError` 分支的行为：

| 情况 | 动作 |
|---|---|
| 还有额度（第一次撞重复） | `blocked_question = dup.question`；`duplicate_retries -= 1`；`continue`（同一次调用的 `step_deadline_at` 继续用，不再加预算） |
| 额度用完（第二次仍重复） | 重抛 `DuplicateQuizError`，消息写成「与这套里已有的题目重复，重问一次仍未通过」 |

worker `:414` 的 `except Exception` 接住它 → `failed += 1`、`last_error` 由 `_brief:189` 落成卡片文案 → 卡片 `partial` 且**看得见原因**；用户点「补全」（`fill_failures`）时 `avoid_questions` 已经带上那道题，重试有真实机会成功。

> 为什么不是「返 `None` 留空、不记失败」：R3 的 `None` 专表「这一位已被别人占」，是预期结果不是失败。重复题耗尽额度和它不是一件事，混用会让卡片显示 `4/5` 而 `failed_count = 0`，用户不知道第 5 道去哪了。

### 3.3 「同题」怎么算

新增纯函数 `_normalize_question(text)`：去掉所有空白与标点（含全角）、全角转半角、`casefold()`、剥掉题号前缀（`1.` `（1）` `一、`）。判同 = 归一化后**全等**。

- 主判据在内存：`generate_quiz_with_verification` 在 `_generate_quiz_by_llm` 返回后先拿 `avoid_questions`（worker 维护的整套题干）比一遍，命中就直接走重问分支——省一次 INSERT 往返，也省一次锁。
- `_save_quiz:1592` 的 SQL 查重**保留**为竞态兜底（它只能按原文相等，除非加表达式索引，本单不加），命中时抛同一个异常，两条路收敛到同一行为。

> 为什么不是调研里推荐的「题干 embedding 余弦 > 0.85」：题干没有向量，语义去重要么每题多买一次 embedding、要么新建一张去重表；Q1 只承诺「同一道题别出两遍」，近义题去重留到有质量门之后（§12）。

### 3.4 `avoid_questions` 现在怎么用，要补什么

现状：worker `:394` 只在对按资料路径加载；`:451` 每题 append；`_render_avoid_block:313` 只取**最近 20 道**（`_MAX_AVOID_QUESTIONS:210`），放在 prompt 尾部，措辞是「不要重复，换个角度」。

三个要补的：

1. **重复的那道题可能被 20 道挤掉**。新增 `_render_blocked_block(question)`，独立于 avoid 块、放在它**前面**，措辞明确：「上一版生成的题目与这套里已有的题重复了：`<题干>`。这一道必须换一个考法（换问法、换侧面、换干扰项），不得与下面任何一道相同。」
2. `_render_quiz_prompt:374` 与 `_generate_quiz_by_llm:1364` 各加一个 `blocked_question` 参数（纯透传）。
3. `_MAX_AVOID_QUESTIONS` 维持 20。题数上限 50、题干平均 30–60 字，全塞进去约 2000–3000 字，会把支撑片段挤到 prompt 角落——「防重复」不该盖过「按资料出题」。

---

## 4. Q1-3 试卷接资料

### 4.1 试卷手里有什么

试卷**不是没数据**，是没有向量：

- `ingest():122-174` 对 exam 同样写 `chunks`：PDF 一页一行（`pdf_parser.parse_pages:17`），DOCX 整份一行（`docx_parser.parse_pages:19`），`embedding` 全 NULL，`section_idx` 全 NULL，`page_number` PDF 有值 / DOCX 为 NULL
- `read_document`（`vector_store.py:176`）就是按这些行读的

也就是说：**试卷的「节」是页，而页早就在库里**。

### 4.2 改法

1. **`_prepare_sources:514`**：删掉 `snapshot.get("source") != "material"` 这个早退，条件改成「`source_file_ids` 非空 且 source ∈ {material, past_exam}」，把 `source` 透传给 `prepare_quiz_sources`。
2. **`prepare_quiz_sources:956`** 加参数 `source: str = "material"`，按 source 选单元加载器：

| source | 单元 | 加载器 |
|---|---|---|
| material | 节（`section_idx`） | `list_sections` + `sample_section_chunks` |
| material（无节） | 页码分层样本 | 现状 `sample_chunks`（不改） |
| past_exam | 页（`page_number`，NULL 时整份当一页） | 新增 `sample_exam_pages(file_ids)` |

`sample_exam_pages` 一条 SQL，按 `(file_id, page_number)` 聚成单元，每单元取原文（截到 `_EXCERPT_CHARS:217`）：

```sql
SELECT c.id AS chunk_id, c.file_id, c.page_number, c.chunk_index, c.content,
       COALESCE(nf.display_name, f.original_filename) AS doc_title
  FROM chunks c
  JOIN files f ON f.id = c.file_id
  JOIN notebook_files nf ON nf.file_id = c.file_id AND nf.notebook_id = :notebook_id
  JOIN notebooks n ON n.id = nf.notebook_id AND n.user_id = :user_id
 WHERE nf.is_enabled AND f.user_id = :user_id
   AND f.category = 'exam'
   AND c.file_id = ANY(CAST(:file_ids AS uuid[]))
 ORDER BY c.file_id, c.page_number NULLS FIRST, c.chunk_index
```

`f.category = 'exam'` 写死在 SQL 里（不从参数来）：漏了它就会把课件块当试卷页，而参数是调用方传的，写死是唯一不靠自觉的写法。

3. **配额**：与结构路径共用 `_plan_section_quotas`，unit 的 `idx` 用页号、`label` 用「第 N 页」。页数几十、题数 5–10，等距取页。
4. **知识点**：试卷也提炼，用同一个函数、不同措辞（`_render_extraction_prompt(..., mode="exam")`）：这段 prompt 的角色是「阅卷老师」，要求概括「这一页考的是什么」，`point` 是考点短语，`chapter` 固定「未标注」（试卷没有章节）。
   - 为什么不是「不提炼，直接把页当证据出题」：那样 `quizzes.knowledge_point_id` 恒 NULL，`_section_usage` 无从计量、补缺额会重出同一页，套卡详情也看不到「这套覆盖了哪些考点」。知识点表是「这张卡覆盖了什么」的唯一账本。
   - 为什么不是「把字符串『第 3 页』直接当 point、省掉这次调用」：对用户零信息量，且和课件的知识点列表混在一起看不出哪些是考点。
5. **prompt 措辞**：`_render_topic_hint:353` 现在「有片段、没知识点」时返「课件片段」，试卷会写成「生成一道 … 的课件片段 题目」。改为按 `source` 返回「这套试卷 / 试卷第 N 页」。`_evidence_items:253` 的契约里加一个可选 `label`，渲染时优先用它。

### 4.3 试卷要不要向量化

**不向量化**，维持现状。

- 向量检索的用途是「给一个 query 找最像的片段」。出题**没有 query**，要的是「这份试卷的每一页都覆盖到」——目标相反：检索会把相似页挤在一起，配额要的是分散。
- 试卷一份几十页，逐页 embedding 是「只为排序服务」的一次性开销，而按页等距配额不需要它就能给出确定的覆盖面。
- 只有 1–2 份试卷、几十行原文，直接读页的总延迟低于「先 embedding 再检索」。

选择证据的方式：**页号等距配额**（§4.2 第 3 点），不检索。这一条不需要写进 `interface-chunks-to-quiz.md`：它是 Q 线内部的选择，不改任何字段语义。

---

## 5. Q1-4 难度降级为「标注」

### 5.1 删什么

| 删掉的东西 | 位置 |
|---|---|
| `_verify_difficulty_by_glm` | `:1414-1459` |
| `_glm_verify_client` | `:143-157` |
| `_GLM_VERIFY_MODEL` / `_GLM_VERIFY_BUDGET_S` | `:140` / `:162` |
| 校验分支 `verified != difficulty → continue` + `quiz_verified` / `quiz_verification_mismatch` 两条日志 | `:1285-1306` |
| 文件头「GLM-4 二次校验 + 重试逻辑」 | `:1` |

> 为什么不是「保留校验、只把结果记日志」：它换来一个被调研证否的标签，却仍要一次调用、一个 60s 预算、一个绕开 `get_chat_client` 的独立端点（`_glm_verify_client:143`，本身就是第二个故障面）。既然不再用它做判断，留着它就是账单上的一句谎。

删除后 `generate_quiz_with_verification` 的循环只剩：生成 → （可选：重复重问）→ 落库。`_QUIZ_STEP_BUDGET_S:173`（540s）与「外层 3 × 内层 2」的预算算术不变，只是每次尝试少一次 60s 的子调用。

### 5.2 保留什么，语义怎么定

- `difficulty` 字段、`_DIFFICULTY_DESCRIPTIONS:78`、prompt 里的难度描述**全部保留**：它是「按用户选的难度方向出题」，不是「承认这道题是 medium」。
- 语义写进代码注释与文档：`quiz_sets.difficulty` = 用户选的出题方向；`quizzes.difficulty` = 出题时请求的档位，**不是判定结果**。
- 字段名不改。改列名要跟着改 7 个接口的响应与前端类型，收益是零。

### 5.3 失败重试逻辑怎么办

「模型判不符 → 重做」这条路整条消失，所以：

- `medium` 实测 1/2 被整题丢弃的失败模式**从此不存在**（`STATUS.md:69` 那条要删）。
- 外层 `max_retries=3` 保留，语义收窄成「上游偶发」（空正文、JSON 坏、网关 5xx）。`_ask_json:689` 的「同预算再试一次」不动。
- 代价必须写明：**这张卡不再有任何自动质量门**。Q1 不建人审（§12），质量靠 prompt 约束（§6）和用户自己看。

### 5.4 文档与文案怎么说

| 文件 | 改法 |
|---|---|
| `STATUS.md` | 删「难度校验会误杀」整条；「出题预算 / prompt」行补「难度是标注，不做校验」；「明确没做」加一条「难度校准（客观信号 + 分位切档）留到 Q2」 |
| `STATUS.md` 文档地图 / `ROADMAP.md` | Q 线行从「Q1 待开工」改成「Q1 已开单」，链到本文件 |
| 代码注释 | §5.1 那五处 |
| `frontend/src/components/ArtifactRail/QuizGenerateDialog.vue` | 难度分组下面加一行说明：「按所选难度方向出题，不做校验」。选项标签「简单 / 中等 / 困难」不动——它们是描述性的，本身不构成「已校验」的声称 |
| `docs/archive/spec-r15-unified-model-calls.md`、`docs/review-task-reliability.md`、`docs/quiz-set-design.md` | **不改**。它们是当时的单据，在 git 历史里已经成立；改历史单据等于篡改。删除这件事由 `STATUS.md` + 本文件记录 |

**门禁（可 grep 复跑）**：

```
grep -rn "难度校验\|_glm_verify_client\|_verify_difficulty_by_glm\|quiz_verification_mismatch" backend frontend
```

必须 0 命中（`docs/` 下的历史单据除外）。这条比「记得别这么说」可靠——它进了验收（§9 D2）。

---

## 6. Q1-5 prompt 与产物质量

### 6.1 干扰项

`_QUIZ_PROMPT_TEMPLATE:93-102` 的要求段改成：

```
要求：
1. 题目是单选题或填空题
2. 选择题固定 4 个选项，options 里必须有一项与 correct_answer 逐字相同
3. options 每一项都是纯内容，不要写 "A)" "B)" "1." 这类前缀
4. 错误选项必须是「看起来合理但确实错误」的：同一概念的错细节、相邻概念的混淆、
   常见算错的结果。禁止「以上都对 / 以上都不对」，禁止一眼假的凑数项
5. 返回 JSON，必须包含 question / correct_answer / options / explanation
```

第 2、3 条不是审美要求，是**判分要求**：`quiz_submission_service.py:119` 是 `user_answer.lower() == correct_answer.lower()`，前端提交的是被点中的选项原文（`QuizSetQuestion.vue:115`）。选项带前缀、或正确答案不在选项里，学生选对也判错。今天的 `_QUIZ_EXAMPLE_BLOCK:105` 恰好示范了错误写法（`correct_answer` 裸文本 + `options` 带 `A) `），必须一并改成前后一致的示例。

第 4 条抄的是调研里商业产品的通行要求（干扰项要像真的），也是唯一不需要额外质量门的质量提升点。

### 6.2 `explanation`：存，不删

- 迁移 022 给 `quizzes` 加 `explanation TEXT NULL`；`_save_quiz:1528` 写进去（`_generate_quiz_by_llm:1387` 的返回值里本来就有它）。
- `quiz_set_service._quiz_item:1094` 与 `api/quiz_sets.py:124 QuizSetQuizItem` 加 `explanation`，**但只在已作答时返回**（与 `correct_answer` 同一口径：`latest_attempt` 为 null 就不带）。解析会把答案说出来，作答前给就等于泄题。
- 提交接口（`quiz_submission_service.py:146`）的响应直接带 `explanation`。
- 前端结果面板加一行「解析」（`QuizSetQuestion.vue:152` 的 `<dl>` 里），空就不渲染。

> 为什么不删掉省 token：这段 token 在生成时**已经付过了**（prompt 第 5 条要求它），删掉只是把结果扔掉；它省的是零边际成本，丢的是错题讲解——学习产品最直接的价值。
> 为什么不把它也塞进「判断题目好坏」的循环：那会把一个被证否的自评信号又请回来（§5 刚删掉一个）。

### 6.3 选项可判性守卫（软，不拦题）

新增纯函数 `_options_fit_answer(options, correct_answer) -> bool`：两边走 `_normalize_question` 归一化（复用 §3.3 的那一个）后判「相等或互为子串」。落库前判定：

| 情况 | 动作 |
|---|---|
| `options` 为空 | 填空题，不判定 |
| 有选项且 `_options_fit_answer` 为真 | 单选题照存 |
| 有选项但不匹配 | **降级成填空题**（`options = NULL`）+ 记 `quiz_options_mismatch` 日志 |

> 为什么不是丢弃重问：多花一次 150s 的调用，换一道可能还是排版问题的题。降级成填空题后这道题永远可判（学生输入答案），数据不丢。
> 为什么不是不判：学生选中正确选项却判错，是用户会撞见的硬 bug；而判分链路按本单边界不动，只能在这一侧防。

### 6.4 题型不变

单选（`options` 非空）+ 填空（`options` 为 NULL），与今天一致。**不扩简答**：判分是文本全等，简答要靠 LLM 判分——那是新端点、新成本、新失败面，且直接违反本单「不动判分」（§12）。

---

## 7. 迁移 022（纯加法）

```python
# migrations/022_quiz_sections_and_explanation.py
ALTER_STATEMENTS = (
    "ALTER TABLE quiz_set_knowledge_points ADD COLUMN IF NOT EXISTS section_idx integer",
    "ALTER TABLE quizzes ADD COLUMN IF NOT EXISTS explanation text",
)
```

- 两列都允许 NULL，**不回填**：老知识点的节未知就是未知；老题的解析从来没存过，编一个比留空更糟。
- 不建索引：`section_idx` 只按 `set_id` 分组读，一张卡的知识点最多几百行，`ix_quiz_set_knowledge_points_set` 够用。
- 幂等：两条 `ADD COLUMN IF NOT EXISTS`，重复执行是 no-op。
- **部署顺序**：先跑 022，再起新代码。`models.py` 先加列、库里没有 → 任何 `SELECT quiz_set_knowledge_points` / `SELECT quizzes` 都会 `UndefinedColumn`，而 `create_all` 只补表不补列。
- 回滚：`DROP COLUMN`（老代码不认这两列，多出来也不影响）。

模型侧同步：`QuizSetKnowledgePoint.section_idx`（`storage/models.py:485` 类）、`Quiz.explanation`（`:427` 类）。

---

## 8. 提交顺序（c1–c6）

| 步骤 | 内容 | 为什么排在这 |
|---|---|---|
| c1 | 迁移 022 + `models.py` 两列 | 后面每个改动都要用其中至少一列 |
| c2 | 结构路径：`list_sections` / `sample_section_chunks` / `_plan_section_quotas` / `_plan_quizzes_by_section` / `_section_usage` / `_points_by_section` + `prepare_quiz_sources` 分流 + 纯函数单测 | 最大的一块，单独可回滚（`if sections:` 一处开关） |
| c3 | 难度降级：删校验 + 清测试 + 文档与文案 | 放 c4 **之前**：循环里少一条分支，c4 的重问逻辑就不用跟「难度重做」交错 |
| c4 | 重复题重问一次：`DuplicateQuizError` + `_normalize_question` + `blocked_question` + worker 计数 | 依赖 c3 之后的简单循环 |
| c5 | 试卷接资料：`sample_exam_pages` + `_prepare_sources` 放开 + `_render_topic_hint` 措辞 | 复用 c2 的配额机器 |
| c6 | prompt 与产物质量：干扰项 / 选项前缀 / `_options_fit_answer` / `explanation` 落库与接口 / 前端一行解析 | 只动模板与读侧，随时可合 |

每步跑两套测试（`pytest` / `-m integration`）。

合并后把本文件移进 `docs/archive/`，并在 `docs/archive/README.md` 的表里登记一行（与 R1–S1 同一口径）。`STATUS.md` / `ROADMAP.md` 的改动在 c3（难度）与 c6（产物）两次提交里落地，不单独开一提交。

---

## 9. 验收

### 9.1 「改前红」清单

| # | 用例 | 改前 | 改后 | 取证方式 |
|---|---|---|---|---|
| A1 | `test_section_plan_spreads_quizzes_across_sections`：造 12 节（`section_idx` 0–11，每节 2 块）、`requested_count=4` | `AttributeError: list_sections`（红） | 计划命中 4 个**不同**节，`min(section_idx) <= 1` 且 `max >= 10` | pytest + `quiz_sections_planned` 日志里的节号列表 |
| A2 | `test_section_plan_covers_every_file`：3 份文件、N=4 | 红 | 每份文件 ≥1 节 | 同上 |
| A3 | `test_section_quota_caps_two_quizzes`：8 节、N=20 | 红 | 计划长度 16，`quiz_sources_shortfall` | pytest |
| A4 | `test_section_rerun_skips_saturated_sections`：先出满 2 题的节，再跑一次补缺额 | 红 | 第二次不再选那几节 | 两次计划对比 |
| A5 | 退回不变：现有 `test_sampling_covers_the_whole_page_range_for_pdf`（`test_quiz_materials.py:546`）与 `test_sampling_falls_back_to_chunk_index_for_docx:579` **断言一字不改** | 绿 | 绿 | 直接跑 |
| A6 | **真链路：题目分散在多个节** | 红（`quiz_set_knowledge_points.section_idx` 列不存在，取证 SQL 直接 `UndefinedColumn`） | 5 道题落在 ≥4 个不同节 | 上传 `os-ch3-scheduling.docx`（H1×1 + H2×7，S1 验收同一份夹具）出 5 题，跑 SQL：`SELECT q.slot, kp.section_idx, kp.chapter FROM quizzes q JOIN quiz_set_knowledge_points kp ON kp.id = q.knowledge_point_id WHERE q.set_id = '<id>' ORDER BY q.slot;` 输出里 `COUNT(DISTINCT section_idx) >= 4` |
| B1 | `test_duplicate_question_reasks_once`：剧本第 1、2 次同题干、第 3 次不同 | 现状：静默返已有行，槽位空、`failed_count=0`（红） | 第 2 次调用 prompt 含「上一版重复」，题最终落库 | 抓 prompt + `COUNT(quizzes)` |
| B2 | `test_duplicate_twice_fails_the_slot`：三次同题干 | 现状同上（红） | `failed_count=1`，卡片 `partial` 且 `error_message` 含「重复」，`slot` 仍空 | DB + API 响应 |
| B3 | `test_normalize_question_ignores_spacing_and_prefix`（纯函数） | 函数不存在（红） | 绿 | pytest |
| C1 | `test_exam_generation_uses_exam_pages`：exam 文件 6 页、无向量、`source=past_exam`、N=3 | 现状：`source_chunk_ids` 为 NULL、prompt 含「数据库系统」（红） | `source_chunk_ids` 非空、prompt 不含「数据库系统」、含页号 | 抓 prompt + 落库列 |
| C2 | `test_exam_units_are_pages`：同上 | 红 | 3 道题来自 3 个不同 `page_number` | `source_pages` 三值互不相同 |
| D1 | `test_quiz_saved_when_verifier_disagrees`：`_FakeVerdictChat("hard")` + 请求 `medium` | 现状：3 次后 `ValidationError`，0 道题（红） | 直接落库，`difficulty='medium'` | pytest |
| D2 | grep 门禁（§5.4 那条命令） | 20+ 命中（红） | 0 命中 | 命令输出贴进 PR |
| E1 | `test_choice_quiz_is_answerable`：剧本回 `options=["A) 原子", …]`、`correct_answer="原子"` | 现状：原样落库，提交「A) 原子」→ `is_correct=false`（红） | 降级成填空题（`options=NULL`），提交「原子」→ `true` | 两条断言 + `quiz_options_mismatch` 日志 |
| E2 | `test_explanation_hidden_until_answered` | 列不存在（红） | 详情作答前不带 `explanation`，提交响应带、`latest_attempt` 后详情也带 | API 断言 |
| E3 | prompt 断言：含「4 个选项」「看起来合理但确实错误」「不要写 A) 前缀」 | 红 | 绿 | `test_prompt_without_evidence_is_stable`（`test_quiz_generation_seam.py:171`）会因模板变更而红，**这是有意的契约变更**，同一次提交更新它 |

### 9.2 要删/要改的既有测试（c3 的清理范围）

`_FakeVerdictChat` 与 `_glm_verify_client` 的 monkeypatch 分布在 7 个文件：

`test_quiz_materials.py:228/677/847/896/1030`、`test_quiz_generation_seam.py:143/278/317`、`test_quiz_outside_tx.py:141/222/281/359`、`test_quiz_sets_api.py:641`、`test_quiz_set_service.py:158`、`test_upstream_policy.py:348-419`。

其中 `test_upstream_policy.py` 的 `test_glm_verify_client_keeps_the_zhipu_endpoint` 与「难度校验走 ChatClient」那条**整条删除**（它验的东西不再存在）；其余是「把校验替身塞进去让生成跑完」的脚手架，删掉 `monkeypatch.setattr` 一行即可，断言不动。

### 9.3 两套基线

- `pytest`：385 → 允许净增（新增 A/B/C/D/E 用例），减掉 §9.2 删的那些
- `pytest -m integration`：164 → 同上
- 前端：`pnpm test` / `vue-tsc --noEmit` / `pnpm build` 全绿；`frontend/e2e/quiz-gen-materials-verify.mjs` 若断言了生成表单文案，随 §5.4 的说明行一起改

---

## 10. 风险与回滚

| 风险 | 触发条件 | 缓解 | 回滚 |
|---|---|---|---|
| **存量语料零效果**：现有 PDF 全部 `section_idx = NULL`，S3 之前按节分题只在 S1 之后新上传的 DOCX/MD/TXT 上生效 | 上线即可见 | 退回路径一行不改；验收必须用新上传的 DOCX 夹具（A6） | `prepare_quiz_sources` 里 `if sections:` 改成 `if False`（一处开关） |
| 「一节一页」语料上按节 ≈ 按页，收益退化（`plan-structure-chunking.md §0.3` 已预警） | `Chapter 03` 这类 slide 课件 | 用 `phase0-corpus-structure.md` 的体检数据先判「节数/页数」；>0.8 就不在文档里宣称覆盖改善，只宣称「选择题不落在同一页」 | 同上 |
| S4 重切后 `section_idx` 变陈旧标签 | S4 上线 | `section_idx` 只做分组标签、不做定位；显示仍用 `chapter`（heading_path） | 无需回滚，只影响分组精度 |
| `sample_exam_pages` 漏 `f.category` → 课件块被当试卷页 | 手误 | 条件写死在 SQL 里、参数不参与 | 恢复 `_prepare_sources` 的 source 早退（一行） |
| 难度门消失 → 题变多、平均质量下降 | 立即 | prompt 加干扰项与选项可判性约束（§6）；Q1 **不承诺**质量提升 | 代码在 git 里，删了就是删了，回滚 = revert c3 |
| 重复重问多烧一次调用 | 真撞重复时 | 只重问一次，共用 `step_deadline_at`（540s） | 把 `duplicate_retries` 默认改成 0 |
| 迁移先于代码 / 代码先于迁移 | 部署顺序错 | 迁移 docstring 写明顺序（§7） | 老代码忽略新列；新代码缺列会立刻 `UndefinedColumn`，不会静默 |
| `_options_fit_answer` 误判 → 单选题被降级成填空 | 答案与选项措辞差异大 | 归一化 + 互为子串，宽判；只降级不丢弃 | 删掉守卫调用（一处） |

---

## 11. 待评审

1. **无节路径的 `chapter`** 要不要也强制「未标注」？`interface-chunks-to-quiz.md` §2 字面如此，但会丢掉今天有意义的模型章节名（`STATUS.md` 真链路实测）。本单选择「保留」。
2. **`_options_fit_answer` 的严格度**：逐字相等 / 归一化相等 / 互含。本单选最宽的「互含」。
3. **试卷要不要提炼知识点**（一次额外 LLM 调用），还是把「第 N 页」直接当 point。本单选提炼。
4. **`MAX_QUIZZES_PER_SECTION = 2` 与 `MAX_QUIZZES_PER_POINT = 2` 并存**：一节只吐出 1 个点时，这一节能拿到的题数由点上限（2）决定，节上限不起作用；一节吐出 2 个点时反过来是节上限（2）在压。要不要让「节上限 3 / 点上限 2」在结构路径生效，让真正的大节能拿 3 题。本单统一 2。
5. **前端是否显示「第 N 节」**（`QuizSetKnowledgePointItem.section_idx`）。本单给字段、不改展示。
6. **`quiz-gen-materials-verify.mjs` 是否断言了表单文案**，需不需要随 §5.4 的说明行同步。
7. **接口约定要不要补两条**（要 S 线确认，按 `interface-chunks-to-quiz.md` §4 的流程）：`chunk_index` 在文件内单调（节内按它排序 = 阅读顺序）；同一文件里 `section_idx` 为 NULL 与非 NULL 的块会不会混存（本单的读法：混存时只用有节的块，并记 `quiz_sections_partial`）。第二条如果不写进约定，S3/S4 的半结构文件会让「按节分配」静默漏块。

---

## 12. 明确不做

- **不扩题型**：不加简答 / 多选多答 / 判断，不动 `quiz_submission_service.py` 的判分（`is_correct` 仍是文本全等）
- **不碰 S 线文件**：`parsers/`、`parsers/ingestion.py`、`storage/models.py` 的 `Chunk` / `DocumentFile` 类、`migrations/021` 及以前
- **不做 C²**（自适应难度：按掌握度选题）
- **不做跨套 / 语义去重**（题干 embedding 余弦、跨 notebook 近 N 套）
- **不做逐题人审**（套卡详情页「不要这题」）——调研说这才是行业的质量门，Q1 只把「自动假门」拆掉，真门留到后面
- **不给试卷向量化**
- **不改 `difficulty` 字段名**与 7 个接口的既有字段形状（只加 `explanation` / `section_idx` 两个可选字段）
- **不做难度校准**（客观语料信号 + 本语料分位切档，Q2）
- **不显示来源角标**（`quiz-gen-from-materials.md` §4 已定，数据照存）
- **不动 `max_tokens`（32000）与截断日志**
- **不动租约 / 空位 / `finish` 的三态推导**（R2/R3 的东西，Q1 只往里面喂计划）
