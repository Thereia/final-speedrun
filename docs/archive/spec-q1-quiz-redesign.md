# Q1 施工单（v2）：出题链路重设

> 2026-11-28。状态：**草案 v2，待评审**（评审点见 §14）。
> 上游：`docs/interface-chunks-to-quiz.md`（S/Q 字段约定）、`docs/quiz-gen-from-materials.md`（现出题设计）、`docs/research/research-quiz-generation.md`（同类产品调研）、`docs/archive/spec-s1-structured-chunking.md`（已落地的结构列）。
> 并行关系：与 S 线（S2 抽图 / S3 PDF 结构 / S4 老数据重切）**并行开发**。本单只读 `chunks.section_idx` / `heading_path` / `page_number`，不碰 `parsers/`、`ingestion.py`、`Chunk` / `DocumentFile`。
> v2 相对 v1 的改动按用户 2026-11-28 拍板的五条决策写，逐条见 §0。行号按当前 HEAD（`STATUS.md` 里 385 / 164 两套全绿那一版）。

---

## 0. v2 处置表

| # | 处置 | v1 是什么 | v2 变成 | 理由 |
|---|---|---|---|---|
| 1 | **改（更彻底）** | 难度「降级为标注」：保留下拉、保留 prompt 里的难度段、只删 GLM 复判 | **难度整条删**：生成表单没有下拉、请求字段删除、prompt 没有难度段、`_DIFFICULTY_DESCRIPTIONS` 删除；`quiz_sets.difficulty` / `quizzes.difficulty` 两列留着不动（新行写 NULL，不写迁移） | 调研结论是「模型自评难度不可靠」，而我们是在**用模型出题时自己按档写**——既然选出题方向的输入也不可信，就不该让用户面对一个不准确的选择。用户拍板：删掉比标注更诚实 |
| 2 | **改** | 题型固定「单选 + 填空」，考试页按 `options` 有无自动分 | **`quiz_types` 是「允许哪些」（列表，≥1，默认两个都选）**，按 slot 轮转保证都出现；模型给的题与请求不符时降级成合法形态；`short_answer` 枚举留位不启用 | 用户原话：「题型选择是选择有什么，而不是选择只要什么」。勾了两种就应该两种都有 |
| 3 | **新增** | 无（v1 只有「难度标注」，没有选题信号） | **薄弱节优先**：出题前现算（本笔记本 + 本用户 + 按节聚合错误率），不建表；在配额里优先占位，上限一半 | 难度删了以后选题少一个信号，而「用户在哪一节错得多」是唯一来自行为、不来自模型自评的信号。「能推导的不落列」 |
| 4 | **新增（bug 修复）** | v1 只在 prompt 侧加了「选项不许带前缀」+ 落库前的软守卫 | **判分归一化** `services/answer_text.py`：提交时两边剥选项前缀、去空白、全角转半角、小写，再比 | 这是现在就踩得到的 bug：`quiz_submission_service.py:119` 是文本全等，而 prompt 示例给的正是 `options: ["A) …"]` + 裸 `correct_answer`，用户选中正确选项会被判错。prompt 侧只能降低概率，判分侧才是根治 |
| 5 | **未改（划界更明确）** | §12 里「不扩简答」 | **简答 + AI 判卷（异步）+ 草稿保存全部留给 Q2**，Q1 只在 `quiz_types` 枚举里留 `short_answer` 的位置，用就 400 | 异步判卷要新表、新队列、新失败面；草稿要新表；判分口径要从「文本全等」变成「模型判」。三块都不该塞进一次出题重设 |
| — | **删掉** | v1 §5「难度降级为标注」整节 | 重写为 §5「删掉难度」，不是改标题 | 决策一 |
| — | **保留** | v1 的按节分题、重复题重问一次、试卷接资料、干扰项要求、`explanation` 落库 | 同 v1，但 §2 的配额函数多一个 `weak_sections` 入参（决策三），§9 的题型分支跟着决策二走 | — |
| — | **未改** | 判分链路（除 bug 修复）、做题页、租约 / 空位 / 三态推导、S 线文件、C²、逐题人审 | 与 v1 一致 | 见 §15 |

**一句话**：**出题的选题单位从「抽样片段」换成「文档里的节」；难度不再存在，换成一个来自答题历史的薄弱节信号；题型是勾选集合而不是单选；判分先修好。**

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
submit_quiz_answer               quiz_submission_service.py:116  答案文本全等 → is_correct
```

（第 1 行在 `api/quiz_sets.py`，第 2–3 行在 `workers/quiz_generation_worker.py`，最后一行在 `services/quiz_submission_service.py`，其余在 `services/quiz_generation_service.py`。）

### 1.2 必须修的现状

| # | 现状 | 位置 | 后果 |
|---|---|---|---|
| 1 | 抽样按**页码**分层，与文档讲了什么无关 | `sample_chunks:868`（`DISTINCT ON (file_id, segment)`，`embedding IS NOT NULL`） | 位置均匀 ≠ 概念均匀：一段 3 页 1 个概念、另一段 3 页 4 个概念，权重一样 |
| 2 | 知识点到题的分配只看「这个点出了几题」 | `_plan_quiz_sources:577` | 题目可能全落在前两节；S1 已经给出 `section_idx`，但 SQL 一个字段都没取 |
| 3 | 撞重复时 `_save_quiz` **返回已有那一题的行** | `:1592-1611`；调用方 `:1320` 只在返 `None` 时跳过 | 槽位空着、`generated` 却 +1、`failed_count` 不增 → 卡片 `partial` 且没有任何原因 |
| 4 | 试卷走 `_prepare_sources` 的 `source != "material"` 早退 | `:522` | `evidence=None` → `_render_topic_hint:353` 落到 `_DEFAULT_TOPIC="数据库系统"`：拿试卷出的题和试卷无关 |
| 5 | 难度是「让模型按档写 + 另一个模型判」 | `:93-102`（prompt）、`:1285-1306`（判）、`:1414`（GLM）、`:78`（档位描述） | 调研已证 LLM 自评难度不可靠；实测 `medium` 1/2 被判不符后整题丢弃（`STATUS.md:69`）。**v2 把整条链删掉**（§5） |
| 6 | 题型只能二选一，且靠模型自觉 | `_QUIZ_PROMPT_TEMPLATE:96`「题目是选择题或填空题」，无类型参数 | 用户想「两种都要」时做不到；同一张卡可能 10 道全是选择题 |
| 7 | 判分是文本全等 | `quiz_submission_service.py:119` | 见 §8：选项带 `A) ` 前缀、答案裸文本 → 选中正确选项也判错 |

### 1.3 难度的 8 个触点（删之前先点清）

| 位置 | 现在 |
|---|---|
| `api/quiz_sets.py:67` | 请求字段 `difficulty: Literal["easy","medium","hard"]`（**必填**） |
| `api/quiz_sets.py:91` / `:134` | 响应字段 `QuizSetItem.difficulty` / `QuizSetQuizItem.difficulty`（可空） |
| `api/quiz_sets.py:208` | 透传给 `quiz_set_service.create` |
| `quiz_set_service.py:99` / `:759-760` | `DIFFICULTIES` 校验 |
| `quiz_set_service.py:738` / `:784` / `:805` | create 参数、落库、日志 |
| `quiz_set_service.py:111` | `_WRITABLE_FIELDS` 里的可写列 |
| `quiz_set_service.py:940` / `:966` | duplicate 复制、`_quiz_item` 回显 |
| `worker:401` | `difficulty=snapshot["difficulty"] or "medium"` |
| `quiz_generation_service.py:78` / `:93-102` / `:660-672` / `:1194` / `:1366` | 档位描述、prompt 首句、`_quiz_session_id` 的默认串、生成与落库的形参 |

前端触点见 §5.3（`QuizSet.difficulty` **非空**类型 + `toQuizSet` 把未知值兜底成 `'medium'`，这两处必须一起改，否则新卡全显示「中等」）。

### 1.4 顺手查出、本单不修的（各一行）

- `validate_file_ids:765-767` 与 `QuizGenerateDialog.vue:74-86` 的注释都说「试卷不切块、`chunk_count` 恒为 0」：**错的**。`ingest():122-174` 对 exam 也写 `chunks`（一页一行、`embedding` NULL），`storage/queries.chunk_count_sql` 数的是行数，所以试卷的 `chunk_count` 是页数。行为上无害，但 Q1-3 正好靠「试卷有页」这件事。
- `UserQuizHistory.vue:179` 自带一份 `difficultyLabel`，与 `lib/quiz-labels.ts:16` 重复；本单只改文案，不合并（合并是纯整理，审稿人看不出行为变化）。

---

## 2. 按节分题（核心）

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
- SQL 按 `(file_id, section_idx)` 排，Python 再按 `file_ids` 的给定顺序重排（与 `validate_file_ids:801` 同一口径）。不按 `file_id` 字典序：那会把用户勾选顺序打乱。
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

新增纯函数：

```python
_plan_section_quotas(sections, count, used_sections, weak_sections) -> list[unit]
```

四个入参：节清单、本次要出几题、每节已出几题、**薄弱节**（§7 产出，可为空）。输出 `[{file_id, section_idx, heading_path, quota}]`，`sum(quota) <= count`。

| 情况 | 规则 | 理由 |
|---|---|---|
| 多文件（F 份，题数 N ≥ F） | 先给**每份文件 1 节**（按请求顺序取该文件第一节），余下 N−F 题在剩下的节上分 | 勾了 3 份资料、题目全来自第 1 份 = 等于没勾 |
| 薄弱节（§7） | 覆盖轮里先排薄弱节，最多占 `ceil(N/2)` 个名额；余下名额在剩余节上等距抽 | 「优先占用配额」而不是加权排序，理由见 §7.4 |
| 节数 S ≥ 剩余题数 M | 等距取：文档序第 `floor(k*S/M)` 节，k = 0..M−1 | 「取前 M 节」等于把题挤在开头，`sample_chunks` 就是为了修这个才分层的 |
| S < N | 第一轮每节 1 题；余下按（薄弱优先，其次 `char_total` 降序）补第 2 题 | 长节概念密度高；薄弱节已经在前面 |
| 每节上限 | `MAX_QUIZZES_PER_SECTION = 2`（新常量） | 与「一题一点、同点最多 2 题」（`quiz-gen-from-materials.md` §8 已定）对齐；一节最多吐 2 个点（`POINTS_PER_EXCERPT`），不设上限会出到 4 题 |
| `N > 2S` | 只出 `2S` 道，worker 按现状落 `partial` 并写清原因 | 不硬造：§8 已定「知识点不够就少出题」 |
| 补缺额（重跑 / 自动重试） | 配额用**已出题数**重算：到达 2 题的节不再入选，只出过 1 题的节仍有资格 | 否则第二次跑又把前 N 节填满，后面的节永远没题 |

`used_sections` 由新增 `_section_usage(set_id)` 给出：

```sql
SELECT kp.file_id, kp.section_idx, COUNT(*) AS used
  FROM quizzes q JOIN quiz_set_knowledge_points kp ON kp.id = q.knowledge_point_id
 WHERE q.set_id = :set_id AND kp.section_idx IS NOT NULL
 GROUP BY 1, 2
```

然后 `_plan_quizzes_by_section(points, quotas, used, quiz_types)` 把「节配额」摊成具体的题计划（`quiz_types` 见 §6.4）：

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

**为什么不是让 `_plan_quiz_sources:577` 同时支持两种排法**：它的签名要多几个可选参数、内部两条排序规则交错，回滚时要把退回路径的行为跟着一起验。新增一个只服务结构路径的纯函数，退回路径继续用原来那个，两者都能单独测。

### 2.3 提炼环节怎么配合

`prepare_quiz_sources:956` 的流程改成：

```
1. units = list_sections(file_ids)            # 有节
   └ 空 → 走 §2.4 退回路径，以下不执行
2. weak = _weak_sections(notebook_id, user_id, file_ids)   # §7，可为空
3. used_sections = _section_usage(set_id)
4. quotas = _plan_section_quotas(sections, count, used_sections, weak)
5. chunks = sample_section_chunks(quotas)     # 只取入选节的片段
6. have = _points_by_section(set_id)          # 已有知识点的 (file_id, section_idx) 集合
7. 只对 have 里缺的节调 _extract_knowledge_points 并 _save_points
8. plan = _plan_quizzes_by_section(_load_points, quotas, _point_usage, quiz_types)
9. sources[i] = {knowledge_point, evidence, quiz_type}
```

第 7 步是这次改动的关键顺序：**先选节、再提炼**。今天的顺序是先提炼全部样本、再分题，代价是「提炼范围 = 抽样范围」，与「这套要考哪几节」无关。反过来之后，提炼输入的大小随**题数**走（N ≤ 50、实际 5–10 段），不随节数走（S 可能 50+），prompt 不会爆。

同一张卡重跑时第 7 步只补缺口（`_points_by_section` 复用），保持 `quiz-gen-from-materials.md` 里「一张卡只提炼一次」的经济性。

### 2.4 没有 `section_idx` 时怎么退

**完全保持现状**：`sample_chunks` → `_extract_knowledge_points` → `_plan_quiz_sources`，一条语句都不改。薄弱节（§7）也在这条路径上不生效（没有节可对齐）。

这也是当前存量数据的**唯一路径**：现有 PDF 全部 `section_idx = NULL`（`pdf_parser.parse:86-96` 固定 `structure_source=SOURCE_NONE`），S3 之前只有 S1 之后新上传的 DOCX / MD / TXT 有节。

**为什么不顺手把退回路径也改成按 `page_number` 分节**：`sample_chunks` 已经按页分层了，再包一层「页 = 节」只是换名字；而它会把 `_plan_quiz_sources` 与 `_plan_quizzes_by_section` 的边界搅在一起，回滚时说不清哪一半是新的。

### 2.5 `chapter` 直接用 `heading_path`

- 结构路径：`chapter = heading_path`（服务端从 chunk 行取，超 200 字截断）；`heading_path` 为 NULL 而 `section_idx` 有值时填「未标注」——按 `interface-chunks-to-quiz.md` §2 的字面约定，不自己编。
- 提炼 prompt 里**删掉「chapter」这项输出**（`_EXTRACTION_PROMPT_TEMPLATE:123-137` 的约束 3 与 JSON 示例里的 `chapter` 键），`_normalize_points:544` 在结构路径不再读模型给的 chapter。
- 退回路径：**保留**模型给的 chapter（现状）。接口文档那句「不再让模型猜」讲的是有 `heading_path` 的块；退回路径没有 heading_path 可用，模型给的章节名今天是有意义的（`STATUS.md` 真链路实测：9 个知识点的章节名像样），删掉是净损失。这一条列入 §14 待评审。

**为什么不是「取 heading_path 的最后一段当 chapter」**：`第3章 词法分析 > 3.1 词法分析程序` 里，最后一段在 56 个二级标题的课件上常常是同一个词，而完整路径能让人看出它属于哪一章。UI 一行显示得下。

### 2.6 知识点表跟着变

`quiz_set_knowledge_points` 加一列 `section_idx INTEGER NULL`（迁移 022），落库时从 chunk 行写入。`page` / `chapter` / `point` 语义不变。

**为什么不用 `quizzes.source_chunk_ids` 反查节**：S4 重切是「一个文件一个事务 DELETE + INSERT」，chunk id 会全换；靠它反查节，重切之后补缺额就算不出「这一节已经出过几题」，而知识点表是**故意反规范化**的（`quiz-gen-from-materials.md` §3.3 已定：只存提炼结果，派生值读时算）。`section_idx` 是标签不是外键：S4 之后它可能指向「第 3 节现在是别的内容」，但不会崩、不会丢行。

**为什么薄弱节也要这一列**：§7 的聚合键就是 `(file_id, section_idx)`，没有它，答题历史和「节」之间没有任何连接。

同时 `quiz_set_service._knowledge_points:1114` 的 SELECT 与 `api/quiz_sets.py:140 QuizSetKnowledgePointItem` 加 `section_idx: int | None`（前端要不要显示「第 N 节」是 §14 待评审）。

---

## 3. 重复题重问一次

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

**`generate_quiz_with_verification:1191`**：加入参 `blocked_question: str | None = None`、`duplicate_retries: int = 1`；异常处理顺序固定为

```python
except DuplicateQuizError:      # 必须排在最前
except (NotFoundException, LeaseLost):
except Exception:
```

| 情况 | 动作 |
|---|---|
| 还有额度（第一次撞重复） | `blocked_question = dup.question`；`duplicate_retries -= 1`；`continue`（同一次调用的 `step_deadline_at` 继续用，不再加预算） |
| 额度用完（第二次仍重复） | 重抛 `DuplicateQuizError`，消息写成「与这套里已有的题目重复，重问一次仍未通过」 |

worker `:414` 的 `except Exception` 接住它 → `failed += 1`、`last_error` 由 `_brief:189` 落成卡片文案 → 卡片 `partial` 且**看得见原因**；用户点「补全」（`fill_failures`）时 `avoid_questions` 已经带上那道题，重试有真实机会成功。

> 为什么不是「返 `None` 留空、不记失败」：R3 的 `None` 专表「这一位已被别人占」，是预期结果不是失败。重复题耗尽额度和它不是一件事，混用会让卡片显示 `4/5` 而 `failed_count = 0`，用户不知道第 5 道去哪了。

### 3.3 「同题」怎么算

用 §8 的 `normalize_question(text)`（去题号前缀 → 去空白标点 → 全角转半角 → `casefold`），判同 = 归一化后**全等**。

- 主判据在内存：`generate_quiz_with_verification` 在 `_generate_quiz_by_llm` 返回后先拿 `avoid_questions`（worker 维护的整套题干）比一遍，命中就直接走重问分支——省一次 INSERT 往返，也省一次锁。
- `_save_quiz:1592` 的 SQL 查重**保留**为竞态兜底（它只能按原文相等，除非加表达式索引，本单不加），命中时抛同一个异常，两条路收敛到同一行为。

> 为什么不是调研里推荐的「题干 embedding 余弦 > 0.85」：题干没有向量，语义去重要么每题多买一次 embedding、要么新建一张去重表；Q1 只承诺「同一道题别出两遍」，近义题去重留到有质量门之后（§15）。

### 3.4 `avoid_questions` 现在怎么用，要补什么

现状：worker `:394` 只在按资料路径加载；`:451` 每题 append；`_render_avoid_block:313` 只取**最近 20 道**（`_MAX_AVOID_QUESTIONS:210`），放在 prompt 尾部。

三个要补的：

1. **重复的那道题可能被 20 道挤掉**。新增 `_render_blocked_block(question)`，独立于 avoid 块、放在它**前面**，措辞明确：「上一版生成的题目与这套里已有的题重复了：`<题干>`。这一道必须换一个考法（换问法、换侧面、换干扰项），不得与下面任何一道相同。」
2. `_render_quiz_prompt:374` 与 `_generate_quiz_by_llm:1364` 各加一个 `blocked_question` 参数（纯透传）。
3. `_MAX_AVOID_QUESTIONS` 维持 20。题数上限 50、题干平均 30–60 字，全塞进去约 2000–3000 字，会把支撑片段挤到 prompt 角落——「防重复」不该盖过「按资料出题」。

---

## 4. 试卷接资料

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

## 5. 删掉难度

**这不是「降级」，是删掉这条链路。** 难度唯一的作用本来是「按用户选的档位出题」，而档位由模型自己写、写完自己还能被另一个模型推翻——两个环节都被证否（`research-quiz-generation.md` §7.1、§10.3）。留一个下拉框，用户以为自己在控制什么。

### 5.1 删什么

| 删掉的东西 | 位置 |
|---|---|
| 请求字段 `difficulty`（必填 `Literal`） | `api/quiz_sets.py:67`、`:208` 的透传 |
| `quiz_set_service.create` 的参数、校验、落库、日志 | `:738`、`:759-760`、`:784`、`:805` |
| `DIFFICULTIES` 常量 | `quiz_set_service.py:99` |
| `_WRITABLE_FIELDS` 里的 `"difficulty"` | `quiz_set_service.py:111` |
| `_DIFFICULTY_DESCRIPTIONS` + prompt 首句的难度段 | `quiz_generation_service.py:78`、`:93`（模板首行）、`:384-385` 的 `difficulty_desc` |
| `_verify_difficulty_by_glm`、`_glm_verify_client`、`_GLM_VERIFY_MODEL`、`_GLM_VERIFY_BUDGET_S`、校验分支 | `:1414-1459`、`:143-157`、`:140`、`:162`、`:1285-1306` |
| `generate_quiz_with_verification` / `_generate_quiz_by_llm` / `_save_quiz` 的 `difficulty` 形参与回填 | `:1194`、`:1269-1277`、`:1313`、`:1366`、`:1535` |
| `_quiz_session_id` 里用难度拼的兜底串 | `:660-672` → `f"quiz-{set_id}"` |
| worker 传难度 | `:401` |
| 前端下拉与状态 | `QuizGenerateDialog.vue:14/35-39/52/136/156/193-206` |

> 为什么不是「保留校验、只把结果记日志」：它换来一个被调研证否的标签，却仍要一次调用、一个 60s 预算、一个绕开 `get_chat_client` 的独立端点（`_glm_verify_client:143`，本身就是第二个故障面）。既然不再用它做判断，留着它就是账单上的一句谎。

### 5.2 数据库列留着，不写迁移

`quiz_sets.difficulty`（`models.py:375`）与 `quizzes.difficulty`（`:446`）都已经是 `nullable=True`，**新行写 NULL 即可**，不需要 `DROP COLUMN`，也不需要迁移。

> 为什么不删列：删列会让回滚变成「数据回不来」，而这两列装着历史套卡的难度，是过去某次出题的记录。留着零成本。

### 5.3 7 个接口 / 响应字段的影响（必须写清）

**请求侧删掉，响应侧保留**——这两侧不对称是有意的：

| 端点 | 请求 | 响应 |
|---|---|---|
| `POST /api/quiz-sets` | **`difficulty` 字段删除**；老客户端多传会被 Pydantic 默认忽略（`extra="ignore"`），不 422 | 新卡 `difficulty` 恒 `null`（字段仍在，可空） |
| `GET /api/quiz-sets` | 无 | 老卡照旧有值，新卡 `null` |
| `GET /api/quiz-sets/{id}` | 无 | 同上；每题 `QuizSetQuizItem.difficulty` 新卡恒 `null` |
| `PATCH /api/quiz-sets/{id}` | 无（只改标题） | 同上 |
| `POST …/fill-failures` | 无 | 同上 |
| `POST …/duplicate` | 无 | 复制出的卡随源卡（老卡有值、新卡 `null`）；`duplicate:940` 照抄 `origin.difficulty` 的行为保留 |
| `DELETE /api/quiz-sets/{id}` | 无 | 204 无 body |

> 为什么请求侧删除而响应侧保留：请求侧留着一个不生效的字段，下一个人会当它是功能；响应侧删掉会打断 20+ 处前端夹具（`quiz-set-detail.test.ts` 等）和历史页的「按难度分类」维度（`UserQuizHistory.vue:29-40`）。两侧代价差一个数量级。

**受影响的第 8 个端点（不在 7 个里，但用户看得见）**：`GET /api/user/quiz-history`（`quiz_submission_service.py:358`）。后端 `by_difficulty` 已经用 `row["difficulty"] or "unknown"` 兜底（`:311`），所以新题会落进 `"unknown"` 桶；前端 `UserQuizHistory.vue:179` 的本地 `difficultyLabel` 没有 `unknown` 这一项，会原样显示英文 `unknown`。**改一行文案：「未标注」。** 难度筛选项（`:51-52`）对新题无效——这条接受，写进 §15。

### 5.4 前端要一起改的三处（不改就会显示假难度）

| 位置 | 现在 | 改成 | 为什么必须改 |
|---|---|---|---|
| `api/quiz-sets.ts:38` / `:158-160` | `difficulty: QuizDifficulty`（**非空**）；未知值兜底成 `'medium'` | `QuizDifficulty \| null`；兜底成 `null` | 否则每张新卡都显示「中等」，是纯粹的假信息 |
| `lib/quiz-set-cards.ts:78`、`QuizSetDetail.vue:85` | 副标题固定拼 `difficultyLabel(set.difficulty)` → 「5 题 · 中等」 | `null` 时只拼题数 | 同上 |
| `QuizSetQuestion.vue:96` | 每题固定渲染难度标签，`null` 显示「未标注」 | `v-if="question.difficulty"` 才渲染 | 一套 5 题全挂「未标注」是噪音 |

`lib/quiz-labels.ts:16` 的 `difficultyLabel(null) = '未标注'` **保留**：历史页与老卡还要用它。

前端测试同步：`quiz-generate-materials.test.ts:102`（断言提交 payload 里有 `difficulty: 'medium'`）、`artifact-rail.test.ts:210/218`（点第 3 个难度按钮并断言 `difficulty: 'hard'`）、`quiz-sets-api.test.ts` 与 `quiz-set-detail.test.ts` 的夹具（`difficulty` 留给老卡用例，新卡用例改成 `null`）。

### 5.5 prompt 变成什么样

删掉 `{difficulty_desc}` 之后首句是：

```
生成一道 {topic_hint} 题目。
```

> 为什么不是「改成 `生成一道难度适中的题目`」：那还是让用户以为存在难度控制，只是换了个说法；而且「适中」没有任何可执行的含义。

### 5.6 门禁（可 grep 复跑）

```
grep -rn "难度校验\|_glm_verify_client\|_verify_difficulty_by_glm\|_DIFFICULTY_DESCRIPTIONS\|quiz_verification_mismatch" backend frontend
```

必须 0 命中（`docs/` 下的历史单据除外）。这条进验收（§12.1 B5），比「记得别这么说」可靠。

---

## 6. 题型是「允许哪些」

用户原话：「题型选择是选择有什么，而不是选择只要什么。」

### 6.1 请求

```python
QUIZ_TYPES = ("single_choice", "fill_blank")
QUIZ_TYPES_RESERVED = ("short_answer",)        # Q2 启用，本单只占位

class CreateQuizSetRequest(BaseModel):
    ...
    quiz_types: list[Literal["single_choice", "fill_blank", "short_answer"]] | None = None
```

- 省略 / `null` → 两个都选（等于现状，见 §6.6）。
- 空列表 `[]` → **400**「至少选一种题型」。
- 含 `short_answer` → **400**「暂不支持简答题（Q2）」。
- 重复项去重、按 `QUIZ_TYPES` 的固定顺序归一（顺序决定轮转序列，必须可复现）。

> 为什么把 `short_answer` 放进 `Literal`（能过 Pydantic）而不是让 Pydantic 直接 422：放进枚举，OpenAPI 里就能看到「有这一项、但没启用」，错误信息也能是「Q2」而不是「字段非法」。代价是多一层服务层校验——写在校验清单里，不漏。

### 6.2 落库：需要一列

`quiz_sets.quiz_types JSONB NOT NULL DEFAULT '["single_choice","fill_blank"]'`（迁移 022 第三列）。

> 为什么每道题的题型**不落列**，而套卡的「允许集合」**必须落列**：每道题的题型从 `options` 有无就能推出来（前端 `QuizSetQuestion.vue` 的 `isChoice` 一直这么推），落一列就是第二份真相。但「这套允许哪些」是**生成前的输入**，而生成在另一个进程里跑（`worker 只认库里那一份`，与 `topic` / `source_file_ids` 同理），不落库就传不过去。
> 老卡由 `DEFAULT` 拿到「两种都允许」，语义与它们当时的行为一致，不需要回填。

### 6.3 校验位置

`quiz_set_service.create`（`:732`）在**落库前**校验（与 `difficulty` 校验原来所在的位置相同，`:757-763` 那一块旁边），不在 Pydantic 里做业务判定：
- 空列表 → 400
- `short_answer` → 400
- 未知值 → Pydantic 422（枚举已经兜住）

### 6.4 分配：按 slot 轮转

```python
quiz_type = allowed[slot % len(allowed)]
```

- `slot` 是题在套卡里的逻辑位置（`0 … requested_count-1`，`free_slots` 的同一口径）。
- 于是「勾两种 → 5 题」得到 选择/填空/选择/填空/选择，两种都出现；「勾两种 → 6 题」严格一半一半。
- **补缺额时同一个 slot 拿到同一个题型**：位置不变 → 类型不变，重跑不会把整张卡洗成单一题型。
- **前置（评审必修）**：`quiz_set_service.snapshot()` 现在只返回 `user_id` / `source_file_ids` / `topic` + summary，**没有 `quiz_types`**。c1 或 c4 必须把它加进 `snapshot()`（一条 `SELECT` 多取一列），否则下面这行拿不到输入、§6.4 不可实现。
- **用哪个下标（评审必修）**：必须用**绝对 `slot` 值**取模（`allowed[slot % len(allowed)]`），**不能用 `enumerate(slots)` 的 `index`**。补缺额时空位是稀疏的（例如只剩 3、4 两格），用 index 会让这两格拿到 `allowed[0]`、`allowed[1]`，违背「位置不变 → 题型不变」。
- 算在哪：worker `_run_pipeline:396` 的循环里按 `slot` 取（`allowed` 来自 `snapshot["quiz_types"]`），与 `source` 一起传给 `generate_quiz_with_verification(quiz_type=…)`，再由 `_render_quiz_prompt` 选要求段与示例块（§6.7）。

> 为什么不是随机：随机可能十道全是选择题（`STATUS.md` 里该现象已经出现过）；也不可复现，补缺额时题型分布无人能预测。
> 为什么不是「按计划顺序轮转」：计划重排（节变了、知识点变了）会让同一位置换类型，同一个 bug 换个地方犯。

### 6.5 模型给的题与请求不符：降级，不丢弃

落库前 `_coerce_quiz_type(generated, wanted)`：

| 请求 | 模型返回 | 处理 |
|---|---|---|
| `single_choice` | `options` 非空且 ≥2 | 直接存 |
| `single_choice` | `options` 为空 / 只有 1 个 | **当填空题存**（`options = None`），记 `quiz_type_degraded` |
| `fill_blank` | `options` 为空 | 直接存 |
| `fill_blank` | `options` 非空 | **丢掉 `options`，当选择题存**，记 `quiz_type_degraded` |

> 为什么不是「不符就重问/丢弃」：重问要多烧一次 150s 调用，丢弃要空出一个位置（用户看到 4/5）。降级后的题仍然是可判分的合法题，只是题型可能不在勾选集合里——这比空位好。
> 为什么不是「照原样存」（请求填空却存成选择）：那会让「勾了哪些」与实际产物无关，勾选就成了装饰。

### 6.6 默认值就等于现状

省略 `quiz_types` → `["single_choice","fill_blank"]` → 轮转后两种交替出现。这与「改造前靠模型自觉」的差别是**可预期**，而不是产物类型集合变了。老卡不受影响（它们的题已经存好了）。

### 6.7 prompt 与前端

- prompt：`_render_quiz_prompt` 加 `quiz_type` 参数，要求段按类型分支：
  - `single_choice`：「出单选题：4 个选项，`options` 里必须有一项与 `correct_answer` 逐字相同，选项不写 `A)` 这类前缀」
  - `fill_blank`：「出填空题：`options` 必须是 `null`，`correct_answer` 是一个可逐字比对的短语」
- 示例块拆成两个（`_QUIZ_EXAMPLE_CHOICE` / `_QUIZ_EXAMPLE_FILL`），按类型选。现在的 `_QUIZ_EXAMPLE_BLOCK:105` 是选择示例，**而且它教了错误写法**（`options` 带 `A) `、`correct_answer` 裸文本，见 §8）。
- 前端生成表单：三个选项，单选 / 填空可勾（默认都勾），简答置灰 + 标题「简答题与 AI 判卷在 Q2」。提交时 `quizTypes` 为空不发请求（与后端 400 对齐，本地先拦）。
  > 为什么灰着而不是不渲染：枚举里已经有这一项，用户看得到进度预期；为什么不在 Q1 打开：判分链路还是文本全等。

---

## 7. 薄弱节优先（替代难度做选题信号）

### 7.1 不建表，出题前现算

新增 `QuizGenerationService._weak_sections(notebook_id, user_id, file_ids)`，一条 SQL：

```sql
WITH latest AS (
    SELECT DISTINCT ON (h.quiz_id) h.quiz_id, h.is_correct
      FROM user_quiz_history h
     WHERE h.user_id = :user_id
       AND h.notebook_id = :notebook_id
     ORDER BY h.quiz_id, h.created_at DESC, h.attempt_number DESC
)
SELECT kp.file_id, kp.section_idx,
       MAX(kp.chapter)                             AS heading_path,
       COUNT(*)                                    AS attempted,
       COUNT(*) FILTER (WHERE NOT l.is_correct)     AS wrong
  FROM latest l
  JOIN quizzes q ON q.id = l.quiz_id
  JOIN quiz_set_knowledge_points kp ON kp.id = q.knowledge_point_id
 WHERE kp.section_idx IS NOT NULL
   AND kp.file_id = ANY(CAST(:file_ids AS uuid[]))
 GROUP BY kp.file_id, kp.section_idx
```

- 口径与 `/api/user/quiz-history` 一致：**每题只算最后一次尝试**（`DISTINCT ON (quiz_id)`，同 `_latest_attempts:1142` 的思路），否则「先错后对」会被算成一次错误。
- `attempted` 是**做过的题数**（每题最后一次），不是答题次数——名字这么起是为了不撒谎。
- 限本笔记本 + 本用户：跨笔记本的同一节课内容不同（`files` 按 sha256 去重，但节边界跟切法走），跨用户没有意义。
- 只统计**本次勾选的文件**（`kp.file_id = ANY(...)`），否则会拿另一门课的错误率来排这节课的节。

> 为什么不是建一张 `section_mastery` 表：项目规矩是「能推导的不落列」（`quiz-gen-from-materials.md` §3.3 同一条）。这张聚合一屏能看完（题数上限 50/套、笔记本里通常几套），现算来得及；建表就要处理「做题时更新」「删卡时回滚」「历史口径变化」三件事，全是新 bug 面。

### 7.2 冷启动：没有历史就不改变任何行为

`_weak_sections` 返回空字典时，`_plan_section_quotas` 的排序键退化成「文档序 / `char_total`」，与 §2.2 的规则**逐项相同**。

**这不是一个 `if` 分支，是入参为空**：同一个函数、同一段循环，只是薄弱列表没有元素。所以「不得报错、不得少出题」是结构性的，不靠额外分支保证。验收里有一条把它钉住：冷启动的计划与 v1 计划逐项相等（§12 G4）。

### 7.3 样本太少：最小尝试次数 2

`MIN_WEAKNESS_ATTEMPTS = 2`：`attempted < 2` 的节**不参与薄弱排序**（仍参与普通分配）。

> 为什么不是「答过 1 题就算」：一节通常只出 1–2 题，一次手滑就是 100% 错误率，而这一节此后再也不会多出题 → 样本永远是 1 → 它会**永久**霸占薄弱名额。≥2 让规则要求至少两次独立证据。
> 为什么不是 3：一张 5 题的卡，一节平均 1–2 题，要求 3 次就等于「Q1 上线后头几张卡永远没有薄弱节」，这个功能会显得没生效。2 是「两张包含这节的卡」或「同一节的两道题都错过」，够用且到得了。

### 7.4 与按节分配的关系：优先占配额，上限一半

**硬优先 + 上限**：

- 覆盖轮（每节最多 1 题）里，先放薄弱节，最多占 `ceil(N/2)` 个名额；剩余名额在**其余节**上照 §2.2 的等距规则抽。
- 补第 2 题时排序键是「薄弱优先，其次 `char_total` 降序」。

> 为什么不是加权排序（错误率加权后参与等距抽）：等距抽本身就是均匀的，加权在任何一步都落不到地——要么把权重乘进「选哪几节」的间隔里（等于人工调参），要么最后又被等距抹平。
> 为什么要有上限：没有上限时，一个错得多的节会吃掉全部名额，这套题就不再覆盖资料，只覆盖错的题。「一半补弱、一半覆盖」是能对用户解释的规则。
> 为什么不按错误率全序排序后取前 M：那么 `N=5` 时永远选同 5 个节，用户在第二套卡里会看到一模一样的覆盖。

**与「每份文件至少 1 节」的优先级（评审必修，写死成三条，不留解释空间）：**

```
设：文件数 F，本次要出 N 题，薄弱节集合 W（已按 §7.1 口径算好）

① N ≥ F（有资格每文件 1 节）
   第 0 步：每份文件各占 1 节 —— 取该文件的首节（文档序第 0 节）。
            这一步不看 W：勾了几份资料，每份都要有题。
   第 1 步：剩余 N-F 个名额里，先放 W 里的节（按错误率降序），
            最多 ceil(N/2) 个（含第 0 步意外重合的情况）。
   第 2 步：还有余量 → 按 §2.2 的等距规则在其余节上补。

② N < F（没资格每文件 1 节）
   文件选择顺序 = 「该文件是否含薄弱节」→ 文档序。
   即：含薄弱节的文件排在前面，先在它内部取薄弱节；不含的按文档序取首节。
   这一步是唯一允许「薄弱节压过每文件 1 节」的地方——因为名额不够，必须挑。

③ 薄弱节所在文件已经拿到名额（① 的第 0 步已经给了它一节）
   不为它额外挤名额：薄弱节只在第 1 步的剩余名额里竞争。
   若 W 的上限 ceil(N/2) 已满，该文件想多出题只能走「补第 2 题」（§2.2 的
   char_total 降序，薄弱优先）——那时它受「每节上限 2」约束。
```

**三个例子（写进用例，避免实现方自己解释）：**

| 场景 | 结果 |
|---|---|
| F=3、N=5、W={文件2的第5节} | 第0步给三份文件各 1 节（都取首节）；剩余 2 个名额里，文件2第5节占 1，另一个按等距取。最终 5 题落在 3 份文件上 |
| F=3、N=2、W={文件2的第5节} | 名额不够：文件2 因含薄弱节优先入选并取第5节，第2个名额按文档序给文件1的首节。文件3 这次没有题 |
| F=1、N=5、W={第3节} | 第0步给第0节；剩余 4 个名额里第3节占 1（上限 ceil(5/2)=3 未满），其余 3 个按等距取 |

### 7.5 三个明确不覆盖的情况

| 情况 | 行为 | 理由 |
|---|---|---|
| 这套卡是 `duplicate`（「重练」）出来的 | 薄弱点**完全不参与**：`duplicate` 不调 LLM，连 `prepare_quiz_sources` 都不进（`quiz_set_service.duplicate:916`） | 重练的产物是「原题重做」，不是新题；改它等于改了重练的语义 |
| 试卷卡 | 没有薄弱节：试卷的知识点 `section_idx` 是 NULL（§4.2 第 4 点，`chapter` 固定「未标注」），SQL 里被 `section_idx IS NOT NULL` 自然排除 | 粒度是「节」，页级薄弱点留给 Q2；不能拿 `page` 偷偷当 `section_idx`，那是两个语义 |
| 无节资料（退回路径） | 不生效（§2.4） | 没有节可对齐 |

### 7.6 它继承判分 bug 的脏数据（已知代价）

判分 bug（§8）会造出「选对了却记为错」的历史行。这些行在薄弱节统计里就是「错误」，会错误地把某几节排到前面。

- 缓解一：§8 的修复排在薄弱节**之前**（c2 在 c7 之前），新数据不再污染。
- 缓解二：每题只算最后一次尝试 → 用户重做一次就修正。
- 不做的：按时间给 SQL 加下界、或回填历史 `is_correct`（§15）。前者要一个配置项和一次时间点约定，后者是在重写用户的历史答案。

---

## 8. 判分归一化（修 bug）

### 8.1 现状与后果

`quiz_submission_service.py:119`：

```python
is_correct = user_answer_stripped.lower() == correct_answer.lower()
```

而 `_QUIZ_EXAMPLE_BLOCK:105` 教给模型的正是：

```json
"correct_answer": "属性值必须是原子的，不能再分割",
"options": ["A) 属性值必须是原子的", "B) 任何字段都不能为空", ...]
```

前端提交的是被点中的选项原文（`QuizSetQuestion.vue:115` `@click="answer = option"`）。于是 `"a) 属性值必须是原子的" != "属性值必须是原子的，不能再分割"` → **选中正确选项判错**。这不是理论问题：示例里就写着错误答案，模型照抄的概率很高。

### 8.2 改法：一处归一化，两个入口

新增 `backend/services/answer_text.py`：

```python
def strip_option_prefix(text: str) -> str
    """剥掉行首的选项标记：A) / a. / （A） / (1) / ① 等，只在行首、只剥一次"""

def normalize_answer(text: str) -> str
    """strip_option_prefix → 全角转半角 → 去所有空白与标点 → casefold（判分用）"""

def normalize_question(text: str) -> str
    """去题号前缀（1. / （1） / 一、）→ 去空白标点 → 全角转半角 → casefold（查重用）"""
```

判分改成：

```python
is_correct = normalize_answer(user_answer) == normalize_answer(correct_answer)
```

生成侧复用：`_options_fit_answer`（§9.3）用 `normalize_answer`，`_normalize_question`（§3.3）改用 `normalize_question`。

> 为什么不是「只改 prompt 让模型别写前缀」：prompt 只能降低概率，历史题、模型偶发、用户手输都还在；判分是唯一能兜住所有输入的地方。
> 为什么两个函数不合成一个：判分要剥**选项前缀**，查重要剥**题号**，两套规则不同。共用一个内核，但不共用一个名字——否则以后调判分口径会顺手改掉查重。
> 为什么放在 `services/`：它同时被 `quiz_submission_service`（判分）与 `quiz_generation_service`（出题）用，放 `domain.py`（状态词表）或 `storage/queries.py`（SQL）都不合适。

### 8.3 边界：只剥行首，只剥看起来像选项标记的

规则只有三句：**只在行首**、**只剥一次**、**只在匹配 `^[（(]?[A-Za-z1-9①-⑳][）)．.、:：]\s*` 时剥**。`（A）` 出现在答案中间不动。

误剥的代价是零：判分两边用**同一个** `normalize_answer`，答案两侧都带 `A)` 时会被同样剥掉，比较结果不变；只有「一侧有前缀、另一侧没有」的情形会变，而那正是要修的那一类。

验收里有一条正反用例（§12 H2）：`（A）` 在中缀不动、行首的 `A)` 剥掉。

### 8.4 历史数据不回填

`user_quiz_history` 里被误判成 `is_correct = false` 的行**保持原样**。

> 为什么不回填：回填要按新规则重算用户过去每一次作答的对错，等于修改用户的历史成绩；而 `user_answer` / `correct_answer` 都在库里，真想重算随时能算，不急着在 Q1 做。这条写进 §15。

---

## 9. prompt 与产物质量

### 9.1 干扰项（仅选择题）

`_QUIZ_PROMPT_TEMPLATE:93-102` 的要求段按 §6.7 的题型分支重写，选择题部分：

```
2. 固定 4 个选项，options 里必须有一项与 correct_answer 逐字相同
3. options 每一项都是纯内容，不要写 "A)" "B)" "1." 这类前缀
4. 错误选项必须是「看起来合理但确实错误」的：同一概念的错细节、相邻概念的混淆、
   常见算错的结果。禁止「以上都对 / 以上都不对」，禁止一眼假的凑数项
```

第 2、3 条是**判分要求**（§8），不是审美；第 4 条是调研里商业产品的通行要求，也是唯一不需要额外质量门的质量提升点（`research-quiz-generation.md` §10.1）。

### 9.2 `explanation`：存，不删

- 迁移 022 给 `quizzes` 加 `explanation TEXT NULL`；`_save_quiz:1528` 写进去（`_generate_quiz_by_llm:1387` 的返回值里本来就有它）。
- `quiz_set_service._quiz_item:1094` 与 `api/quiz_sets.py:124 QuizSetQuizItem` 加 `explanation`，**但只在已作答时返回**（与 `correct_answer` 同一口径：`latest_attempt` 为 null 就不带）。解析会把答案说出来，作答前给就等于泄题。
- 提交接口（`quiz_submission_service.py:146`）的响应直接带 `explanation`。
- 前端结果面板加一行「解析」（`QuizSetQuestion.vue:152` 的 `<dl>` 里），空就不渲染。

> 为什么不删掉省 token：这段 token 在生成时**已经付过了**，删掉只是把结果扔掉；省的是零边际成本，丢的是错题讲解——学习产品最直接的价值。

### 9.3 选项可判性守卫（软，不拦题）

新增纯函数 `_options_fit_answer(options, correct_answer)`：两边走 `normalize_answer` 后判「相等或互为子串」。顺序固定在 `_coerce_quiz_type`（§6.5）**之后**，只对选择题跑：

| 情况 | 动作 |
|---|---|
| 降级后是填空（`options` 为空） | 不判定 |
| 是选择且 `_options_fit_answer` 为真 | 照存 |
| 是选择但不匹配 | **降级成填空题**（`options = NULL`）+ 记 `quiz_options_mismatch` |

> 为什么不是丢弃重问：多花一次 150s 的调用，换一道可能还是排版问题的题。降级成填空后这道题永远可判，数据不丢。
> 为什么不是不判：判分修好之后（§8）前缀差异已经不影响判分，但「正确答案根本不在选项里」是另一种失败——那时选哪个都错，只能靠这一层兜。

---

## 10. 迁移 022（纯加法）

```python
# migrations/022_quiz_sections_and_explanation.py
ALTER_STATEMENTS = (
    "ALTER TABLE quiz_set_knowledge_points ADD COLUMN IF NOT EXISTS section_idx integer",
    "ALTER TABLE quizzes ADD COLUMN IF NOT EXISTS explanation text",
    "ALTER TABLE quiz_sets ADD COLUMN IF NOT EXISTS quiz_types"
    " jsonb NOT NULL DEFAULT '[\"single_choice\",\"fill_blank\"]'::jsonb",
)
```

- 三列：`section_idx` 允许 NULL（老知识点没节就是没节）；`explanation` 允许 NULL（老题没存过解析，编一个比留空更糟）；`quiz_types` 有 `DEFAULT`（老卡拿到「两种都允许」，与它们当时的行为一致，不需要回填）。
- 不建索引：`section_idx` 只按 `set_id` 分组读（`ix_quiz_set_knowledge_points_set` 够用）；`quiz_types` 只按 `set_id` 单行读。
- 幂等：三条 `ADD COLUMN IF NOT EXISTS`，重复执行是 no-op。
- **不动 `difficulty`**（§5.2）：不删列、不改类型、不写默认值。
- **部署顺序**：先跑 022，再起新代码。`models.py` 先加列、库里没有 → 任何 `SELECT quiz_set_knowledge_points` / `SELECT quizzes` / `SELECT quiz_sets` 都会 `UndefinedColumn`，而 `create_all` 只补表不补列。
- 回滚：`DROP COLUMN` 三列（老代码不认它们）。

模型侧同步：`QuizSetKnowledgePoint.section_idx`（`storage/models.py:485` 类）、`Quiz.explanation`（`:427` 类）、`QuizSet.quiz_types`（`:347` 类，`server_default` 要写，理由同 `category` / `chunker_version`：走迁移的老库拿库级默认值，走 `create_all` 的新库拿这里的 `server_default`，两边必须一致）。

---

## 11. 提交顺序（c1–c8）

| 步骤 | 内容 | 为什么排在这 |
|---|---|---|
| c1 | 迁移 022（三列）+ `models.py` | 后面每个改动都要用其中至少一列 |
| c2 | **判分归一化**：`services/answer_text.py` + `quiz_submission_service.py:119` + 正反用例 | 小而独立，修的是现在就会踩到的 bug；**必须早于 c7**，否则薄弱节学的是 bug 造成的错题 |
| c3 | 删难度：后端（请求字段 / create / worker / prompt / 会话串）+ 前端（表单、卡片、详情、历史页文案）+ 夹具 | 与 c2 相互独立、可单独回滚；放在题型之前，否则题型改动要在带难度分支的模板上做两遍 |
| c4 | 题型：`quiz_types` 校验 / 落库 / 轮转 / 降级 / 两个示例块 / 前端三个勾选 | 依赖 c1（列）与 c3（干净的模板） |
| c5 | 按节分题：`list_sections` / `sample_section_chunks` / `_plan_section_quotas` / `_plan_quizzes_by_section` / `_section_usage` / `_points_by_section` + `prepare_quiz_sources` 分流 | 最大的一块，单独可回滚（`if sections:` 一处开关） |
| c6 | 重复题重问一次：`DuplicateQuizError` + `normalize_question` 接线 + `blocked_question` + worker 计数 | 依赖 c3 之后的简单循环（没有难度分支） |
| c7 | 薄弱节：`_weak_sections` + `_plan_section_quotas` 的 `weak_sections` 入参 + 一半上限 | 依赖 c2（干净数据）与 c5（有节） |
| c8 | prompt 与产物质量：干扰项、`explanation` 落库与接口、`_options_fit_answer`、前端解析一行 | 只动模板与读侧，随时可合 |

每步跑两套测试（`pytest` / `-m integration`）。

合并后把本文件移进 `docs/archive/`，并在 `docs/archive/README.md` 登记一行。`STATUS.md` / `ROADMAP.md` 在 c3（难度）、c4（题型）、c7（薄弱节）三次提交里落地，不单独开一提交。

---

## 12. 验收

### 12.1 「改前红」清单

| # | 用例 | 改前 | 改后 | 取证 |
|---|---|---|---|---|
| A1 | `test_section_plan_spreads_quizzes_across_sections`：12 节（`section_idx` 0–11，每节 2 块）、`requested_count=4` | `AttributeError: list_sections`（红） | 4 个**不同**节，`min(section_idx) <= 1`、`max >= 10` | pytest + `quiz_sections_planned` 日志里的节号列表 |
| A2 | `test_section_plan_covers_every_file`：3 份文件、N=4 | 红 | 每份文件 ≥1 节 | 同上 |
| A3 | `test_section_quota_caps_two_quizzes`：8 节、N=20 | 红 | 计划长度 16，`quiz_sources_shortfall` | pytest |
| A4 | `test_section_rerun_skips_saturated_sections`：先出满 2 题的节，再跑补缺额 | 红 | 第二次不再选那几节 | 两次计划对比 |
| A5 | 退回不变：`test_sampling_covers_the_whole_page_range_for_pdf`（`test_quiz_materials.py:546`）与 `test_sampling_falls_back_to_chunk_index_for_docx:579` **断言一字不改** | 绿 | 绿 | 直接跑 |
| A6 | **真链路：题目分散在多个节** | 红（`quiz_set_knowledge_points.section_idx` 列不存在，取证 SQL `UndefinedColumn`） | 5 道题落在 ≥4 个不同节 | 上传 `os-ch3-scheduling.docx`（H1×1 + H2×7，与 S1 验收同一份夹具）出 5 题，跑：`SELECT q.slot, kp.section_idx, kp.chapter FROM quizzes q JOIN quiz_set_knowledge_points kp ON kp.id = q.knowledge_point_id WHERE q.set_id = '<id>' ORDER BY q.slot;` → `COUNT(DISTINCT section_idx) >= 4` |
| B1 | `test_create_set_without_difficulty`：请求不带 `difficulty` | 422（字段必填）（红） | 201，`difficulty` 为 `null` | API 响应 |
| B2 | `test_legacy_difficulty_field_is_ignored`：老客户端多传 `difficulty: "hard"` | 201 且库里 `hard`（红） | 201 且库里 `NULL`（不 422） | DB |
| B3 | 前端 `quiz-generate-materials.test.ts`：提交 payload | 含 `difficulty: 'medium'`（红） | 不含 `difficulty`，含 `quizTypes` | vitest |
| B4 | 前端 `quiz-set-cards.test.ts`：`difficulty: null` 的卡 | 副标题「5 题 · 中等」（红，假信息） | 「5 题」 | vitest |
| B5 | grep 门禁（§5.6 那条命令） | 20+ 命中（红） | 0 命中 | 命令输出贴进 PR |
| C1 | `test_quiz_types_rotation`：两种、5 题 | 参数不存在（红） | 类型序列 选/填/选/填/选，两种都出现 | 落库行的 `options` 有无 |
| C2 | `test_quiz_types_empty_is_400` / `test_short_answer_is_400` | 红 | 400 + 明确文案 | API |
| C3 | `test_quiz_types_default_both`：省略 `quiz_types` | 红 | 两种都出现（等于现状的可预期版） | 同上 |
| C4 | `test_type_mismatch_degrades`：要选择、模型回 `options=null`；要填空、回了 options | 红 | 前者存成填空、后者丢 options 当选择；两条 `quiz_type_degraded` | DB + 日志 |
| C5 | `test_quiz_types_stable_across_rerun`：出满 3 题后补缺额，槽位 3、4 | 红 | 补出来的类型与 `allowed[slot % n]` 一致，不会因重跑洗成单一题型 | 两次落库行的 `options` 有无 |
| D1 | `test_duplicate_question_reasks_once`：剧本第 1、2 次同题干、第 3 次不同 | 静默返已有行，槽位空、`failed_count=0`（红） | 第 2 次 prompt 含「上一版重复」，题最终落库 | 抓 prompt + `COUNT(quizzes)` |
| D2 | `test_duplicate_twice_fails_the_slot`：三次同题干 | 同上（红） | `failed_count=1`，卡片 `partial` 且 `error_message` 含「重复」 | DB + API |
| E1 | `test_exam_generation_uses_exam_pages`：exam 6 页、无向量、`source=past_exam`、N=3 | `source_chunk_ids` NULL、prompt 含「数据库系统」（红） | `source_chunk_ids` 非空、prompt 不含「数据库系统」、含页号 | 抓 prompt + 落库列 |
| E2 | `test_exam_units_are_pages` | 红 | 3 道题来自 3 个不同 `page_number` | `source_pages` 三值互不相同 |
| F1 | `test_weak_sections_prioritized`：造历史（节 5 错 2 题、节 1 对 2 题）、N=4 | 函数不存在（红） | 节 5 入选且排在计划首位 | pytest + 计划日志 |
| F2 | `test_weak_section_share_capped`：6 个薄弱节、N=4 | 红 | 薄弱节最多占 `ceil(4/2)=2` 个 | 计划 |
| F3 | `test_min_attempts_filters_single_attempt`：某节只做过 1 题且错 | 红 | 该节不参与薄弱排序 | 计划 |
| F4 | `test_cold_start_plan_matches_v1`：无任何历史 | 红（函数不存在） | 计划与 §2.2 规则逐项相等（把「冷启动不变」钉死） | 两个计划对象比对 |
| G1 | `test_submit_with_prefixed_option_is_correct`：`options=["A) 原子","B) 分子"]`、`correct_answer="原子"`、用户选 `"A) 原子"` | **`is_correct=false`（红，用户真踩得到）** | `true` | API 响应 |
| G2 | `test_normalize_answer_strips_prefix_only_at_start`：`（A）` 在中缀不动、行首 `A)` 剥掉 | 函数不存在（红） | 绿 | pytest |
| H1 | `test_choice_quiz_options_are_answerable`：模型回带前缀选项、且 `correct_answer` 不在任何选项里 | 原样落库，没有任何一层发现（红） | prompt 禁令 + `_options_fit_answer` 兜底：不匹配则降级为填空题 | 两条断言 + `quiz_options_mismatch` |
| H2 | `test_explanation_hidden_until_answered` | 列不存在（红） | 详情作答前不带，提交响应带、`latest_attempt` 后详情也带 | API |
| H3 | prompt 断言：含「固定 4 个选项」「看起来合理但确实错误」「不要写 A) 前缀」 | 红 | 绿 | `test_prompt_without_evidence_is_stable`（`test_quiz_generation_seam.py:171`）会因模板变更而红，**有意的契约变更**，同一次提交更新 |
| H4 | 历史页 `by_difficulty` 的 `"unknown"` 桶显示「未标注」 | 显示英文 `unknown`（红） | 「未标注」 | vitest |

### 12.2 要删/要改的既有测试（c3 的清理范围）

- `difficulty` 在 11 个后端测试文件里共 **85 处**（`test_quiz.py` 18、`test_quiz_materials.py` 11、`test_quiz_sets_api.py` 10、`test_quiz_slot.py` 10、`test_quiz_generation_seam.py` 9、`test_quiz_set_worker.py` 9、`test_quiz_outside_tx.py` 5、`test_quiz_worker_shutdown.py` 5、`test_quiz_set_lease.py` 3、`test_upstream_policy.py` 3、`test_quiz_set_service.py` 2）。分三类处理：
  1. **整条删除**：`test_upstream_policy.py:348-419`（`test_glm_verify_client_keeps_the_zhipu_endpoint` 与「难度校验走 ChatClient」那条，验的东西不再存在）、`test_quiz_materials.py:228` 的 `_FakeVerdictChat` 类
  2. **删脚手架一行**：11 处 `monkeypatch.setattr(module, "_glm_verify_client", …)`（`test_quiz_materials.py:677/847/896/1030`、`test_quiz_generation_seam.py:278/317`、`test_quiz_outside_tx.py:222/281/359`、`test_quiz_sets_api.py:641`、`test_quiz_set_service.py:158`）
  3. **改夹具/断言**：其余把 `difficulty=...` 从请求体、构造参数、断言里去掉；`test_quiz_sets_api.py` 里断言响应 `difficulty` 的用例改成断言 `None`
- 前端：`artifact-rail.test.ts:210/218`（难度按钮点击）、`quiz-generate-materials.test.ts:102`（payload 断言）、`quiz-set-detail.test.ts` 与 `quiz-sets-api.test.ts` 的夹具按「老卡有值 / 新卡 null」拆成两组

### 12.3 两套基线

- `pytest`：385 → 允许净增（A/B/C/D/E/F/G/H 新用例），减掉 §12.2 删的那些
- `pytest -m integration`：164 → 同上
- 前端：`pnpm test` / `vue-tsc --noEmit` / `pnpm build` 全绿；三个 e2e（`quiz-sets-verify.mjs` 29 项 / `quiz-gen-materials-verify.mjs` 17 项 / `quiz-sets-real.mjs` 12 项）里凡断言生成表单有难度控件的地方，随 c3 一起改

---

## 13. 风险与回滚

| 风险 | 触发条件 | 缓解 | 回滚 |
|---|---|---|---|
| **存量语料零效果**：现有 PDF 全部 `section_idx = NULL`，S3 之前按节分题与薄弱节都只在 S1 之后新上传的 DOCX/MD/TXT 上生效 | 上线即可见 | 退回路径一行不改；验收必须用新上传的 DOCX 夹具（A6）；`STATUS.md` 如实写「PDF 要等 S3」 | `prepare_quiz_sources` 里 `if sections:` 改成 `if False`（一处开关，同时关掉薄弱节） |
| 「一节一页」语料上按节 ≈ 按页，收益退化（`plan-structure-chunking.md §0.3` 预警） | `Chapter 03` 这类 slide 课件 | 用 `phase0-corpus-structure.md` 的体检数据先判「节数/页数」；>0.8 就不在文档里宣称覆盖改善 | 同上 |
| 删难度 → 老客户端仍传 `difficulty`，若哪天 Pydantic 配了 `extra="forbid"` 就会 422 | 未来改配置 | 本单顺手在 `CreateQuizSetRequest` 上写注释「多传的字段刻意忽略」；验收 B2 钉住当前行为 | 把字段加回来（可选、忽略）即可，无反数据成本 |
| 新卡 `difficulty=null` → 前端某处仍兜底成 `'medium'` | 漏改 | §5.4 三处 + B4 用例；`grep -n "difficulty" frontend/src` 逐个过 | 无 |
| 薄弱节让某几节反复出现，用户觉得「怎么老考这章」 | 错误率高的节 | 一半上限（F2）；弱节只在**有多节可选**时改变选择 | 把 `_plan_section_quotas` 的 `weak_sections` 传 `{}`（一处） |
| 薄弱节吃的历史被判分 bug 污染 | 修复前产生的错题 | c2 早于 c7；每题只算最后一次尝试；`MIN_WEAKNESS_ATTEMPTS=2` | 同上 |
| `quiz_types` 轮转被补缺额打乱 | 重跑 | 类型由 `slot` 决定，位置不变类型不变（§6.4） | 无 |
| 类型降级让产物里出现没勾的题型 | 模型不守要求 | 记 `quiz_type_degraded`；这是「宁可多一道可判的题」的有意取舍 | 改成「丢弃并留空」（需要同时改 worker 计数口径） |
| 判分归一化把填空答案误剥 | 答案本身以 `A)` 开头 | 只剥行首、只剥一次、只剥「字母/数字/圈码 + 分隔符」形态；正反用例 G2 | 把 `normalize_answer` 换成「只去空白 + casefold」（一行） |
| `sample_exam_pages` 漏 `f.category` → 课件块被当试卷页 | 手误 | 条件写死在 SQL 里、参数不参与 | 恢复 `_prepare_sources` 的 source 早退（一行） |
| 迁移先于代码 / 代码先于迁移 | 部署顺序错 | 迁移 docstring 写明顺序（§10） | 老代码忽略新列；新代码缺列会立刻 `UndefinedColumn`，不会静默 |

---

## 14. 待评审

1. **无节路径的 `chapter`** 要不要也强制「未标注」？`interface-chunks-to-quiz.md` §2 字面如此，但会丢掉今天有意义的模型章节名。本单选择「保留」。
2. **`_options_fit_answer` 的严格度**：逐字相等 / 归一化相等 / 互含。本单选最宽的「互含」。
3. **试卷要不要提炼知识点**（一次额外 LLM 调用），还是把「第 N 页」直接当 point。本单选提炼。
4. **`MAX_QUIZZES_PER_SECTION = 2` 与 `MAX_QUIZZES_PER_POINT = 2` 并存**：一节只吐出 1 个点时题数由点上限决定，节上限不起作用；要不要让节上限 3 在结构路径生效。本单统一 2。
5. **薄弱节的「一半上限」取 `ceil(N/2)` 还是 `floor(N/2)`**：`ceil` 在 N=5 时给 3 个弱节名额，`floor` 给 2。本单选 `ceil`。
6. **`MIN_WEAKNESS_ATTEMPTS = 2`**：见 §7.3 的两个理由，若评审认为「一张卡一共 5 题，2 次样本也不算多」，就取消这个门槛（代价见风险表）。
7. **前端是否显示「第 N 节」**（`QuizSetKnowledgePointItem.section_idx`）。本单给字段、不改展示。
8. **历史页的「按难度分类」与难度筛选**：新题没有难度后，这个维度的信息量会随时间衰减。本单只改 `unknown` 文案，不下掉这一块。
9. **接口约定要不要补两条**（要 S 线确认，按 `interface-chunks-to-quiz.md` §4 的流程）：`chunk_index` 在文件内单调（节内排序靠它）；同一文件里 `section_idx` 为 NULL 与非 NULL 的块会不会混存（本单的读法：混存时只用有节的块，记 `quiz_sections_partial`）。第二条不写进约定，S3/S4 的半结构文件会让「按节分配」静默漏块。

---

## 15. 明确不做

- **Q2 的三件事一件都不做**：简答题型、AI 判卷（异步）、草稿保存。本单只在 `quiz_types` 枚举里留 `short_answer` 的位置（用就 400）
- **不回填历史 `is_correct`**（§8.4），也不按时间给薄弱节 SQL 加下界（§7.6）
- **不删 `difficulty` 两列**，不为它们写迁移（§5.2）
- **不删历史页的难度维度**：只把 `unknown` 改文案成「未标注」（§5.3）
- **不碰 S 线文件**：`parsers/`、`parsers/ingestion.py`、`storage/models.py` 的 `Chunk` / `DocumentFile` 类、`migrations/021` 及以前
- **不做 C²**（自适应难度：按掌握度选题）
- **不做跨套 / 语义去重**（题干 embedding 余弦、跨 notebook 近 N 套）
- **不做逐题人审**（套卡详情页「不要这题」）
- **不给试卷向量化**，也不做页级薄弱点
- **不动租约 / 空位 / `finish` 的三态推导**（R2/R3 的东西，Q1 只往里面喂计划）
- **不显示来源角标**（`quiz-gen-from-materials.md` §4 已定，数据照存）
- **不动 `max_tokens`（32000）与截断日志**

---

## 16. Q2 边界（写清，免得下次又要争）

Q2 才开始做、Q1 只留接口位置：

| Q2 项 | Q1 留下的位置 | Q2 要新增的东西 |
|---|---|---|
| 简答题型 | `quiz_types` 枚举里的 `short_answer`（用就 400） | 判分从「文本全等」变成「模型判」；`quizzes` 需要**显式题型列**（`options` 有无分不出简答与填空） |
| AI 判卷（异步） | `quiz_submission_service` 的同步判分路径不动 | 判卷任务表 / 队列 / 轮询或推送、`is_correct` 的三态（对/错/待判）、失败重判、成本上限 |
| 草稿保存 | 无 | 草稿表（`draft_answer`），与 `user_quiz_history` 的「一次提交一行」语义分开 |
| 难度校准 | 无（§5 删干净了） | 客观语料信号 + 本语料分位切档（`research-quiz-generation.md` §10.1 ②） |

**Q1 的承诺边界**：题来源可追（节 + 页 + 知识点）、题型可控、不重复出题、判分正确、薄弱节优先。**不承诺**题目质量（没有自动质量门，也没有人审）。
