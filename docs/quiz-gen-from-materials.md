# 出题接上资料 · 设计（概要）

> 状态：**概要，已按 Astra 审稿修订**。2026-11-26。
> 目标：让题目真的基于「用户勾选的那几份资料」，并且知道这些资料讲的是哪一章、有哪些知识点。

---

## 1. 现在为什么是"凭常识出题"

`_generate_quiz_by_llm(difficulty, topic, evidence=None)`，`evidence` 一直是 `None`：

- prompt 里没有任何课件片段
- `topic` 不传时默认「数据库系统」
- `quizzes.source_chunk_ids` / `source_pages` 恒为 NULL

接缝已经在了，缺的是「谁来生产 evidence」和「怎么按用户选择限定范围」。

---

## 2. 输入：用户勾选的资料

### 2.1 两套勾选必须分开

右栏勾选是 `notebook_files.is_enabled`，管的是**问答检索范围**（全局开关）。
出题需要的是**这一次出题用哪几份**——复用那个开关会让"为出题取消勾选"连带改掉问答范围。

```
POST /api/quiz-sets
{
  "notebook_id": "...",
  "requested_count": 5,
  "difficulty": "medium",
  "source": "material",              // 仍然单选，不支持课件+试卷混选（见 §7）
  "file_ids": ["...", "..."],        // 新增；省略或空数组 = 全部已启用课件
  "topic": "第 3 章 LR 分析"          // 可选方向
}
```

### 2.2 越权与合法性校验（新增，明确到位置）

**位置**：`services/quiz_generation_service.validate_file_ids()`，在 `create_quiz_set` 落库**之前**调用。
**不在 SQL 里兜**（SQL 只能保证"查不到"，没法区分是越权还是文件被删，错误码给不准）。

规则——每个 `file_id` 必须同时满足：

1. 属于该 `notebook_id`（`notebook_files`）
2. 该 `notebook.user_id == 当前用户`（和现有归属校验同一口径）
3. `notebook_files.is_enabled == true`
4. `files.category == 'material'`（`source=past_exam` 时是 `'exam'`）
5. `chunks.embedding` 非空的行数 > 0（没向量化的文件出不了题）

失败语义：

| 情况 | 返回 |
|---|---|
| `file_ids` 里有任何一个不满足上述条件 | **400**，`detail` 指出不合法的 file_id 个数（不回显 id，避免成探测面） |
| `file_ids` 为空但该笔记本没有任何可用课件 | **400**「这个笔记本没有可出题的课件」 |
| 笔记本不存在 / 不属于当前用户 | 404 / 403（沿用现有口径） |

### 2.3 检索端口加文件过滤

```python
async def search(..., file_ids: list[str] | None = None)
# SQL: AND (:file_ids IS NULL OR c.file_id = ANY(CAST(:file_ids AS uuid[])))
```

`None` 时行为不变，现有调用方不传。`list_exam_files` 同样加 `file_ids`。

---

## 3. 中间步：知识点清单

### 3.1 抽样：按页码分层，而不是按 chunk_index

- **PDF**：先取该文件的 `min(page_number)..max(page_number)`，等分成 N 段（默认 5），每段取 1 个 chunk（按 `chunk_index` 最靠前的那个）。这样"第 1 页、第 5 页、第 9 页……"都有代表，不会全挤在开头。
- **DOCX**（`page_number IS NULL`）：退回按 `chunk_index` 等距抽样。
- 一条 SQL 取完（`ROW_NUMBER() OVER (PARTITION BY file_id ORDER BY page_number NULLS LAST, chunk_index)` + 取模筛）。

### 3.2 提炼 prompt（"提炼"但必须落在片段里，不是自由发挥）

```
你在帮老师根据课件出题。下面是同一门课的课件片段。

[片段 1] 《Chapter 03--语法分析.pdf》第 3 页
<原文>

[片段 2] 《Chapter 03--语法分析.pdf》第 7 页
<原文>

请提取这些片段里**明确讲到**的知识点，返回 JSON：
{"knowledge_points": [
  {"file_id": "...", "page": 3, "chapter": "语法分析", "point": "LL(1) 判定条件"}
]}

约束：
1. point 是一个短语（不超过 15 字），必须是片段里真实出现的概念，不要造新名词
2. 每个片段最多提炼 2 个知识点；片段没有明确概念就跳过它
3. chapter 用文件名或片段里的章节标题，判断不出来就给 "未标注"
4. 只返回 JSON，不要解释
```

（相对 Astra 建议的"枚举"，这里保留"提炼"但加了**必须出自片段、不许造词**的硬约束——纯关键词枚举会漏掉"讲了但没写进标题"的概念。）

### 3.3 落库结构（表，不是 JSONB）

新建表 `quiz_set_knowledge_points`：

| 列 | 说明 |
|---|---|
| `id` UUID | 主键，供 `quizzes.knowledge_point_id` 引用 |
| `set_id` UUID | 所属试题集，CASCADE |
| `file_id` UUID | 来源文件，CASCADE |
| `page` int NULL | 页码（DOCX 为 NULL） |
| `chapter` varchar(200) | 章节提示，可能为「未标注」 |
| `point` varchar(200) | 知识点短语 |
| `created_at` | |

**不放 `accuracy` / `question_count`**（Astra 建议里带的两个字段）：它们是**派生值**，每做一道题就变，写进表里必然陈旧。改成读时算——`question_count` 用 `count(quizzes) GROUP BY knowledge_point_id`，`accuracy` 用 join `user_quiz_history`。这是同一个教训（口径只留一处）。

`quizzes.knowledge_point_id UUID NULL REFERENCES quiz_set_knowledge_points(id) ON DELETE SET NULL`。

### 3.4 会话上下文：按优先级取，不是"最近 6 条"

```
1. 最近一次「考点分析 / 讲解 / 类比 / 对比」工具调用的输入与输出（说明学生在啃哪一章）
2. 否则：最近 K 条「有效提问」，K=3；过滤掉纯问候与纯确认（"你好""谢谢""嗯""继续"）
3. 都没有：不带上下文，直接按资料覆盖出题
```

用途只有一个：**决定优先覆盖哪个知识点/章节**。**不进**题目生成的 prompt 正文，避免聊天口语渗进题干。

---

## 4. 生成阶段

- 一题一个知识点（轮流取，不重复分配；知识点数 < 题数时按顺序循环，但同一个点最多 2 题）
- prompt 携带：该知识点 + 支撑它的原始片段（带页码）+ 难度要求 + **已生成的题干列表**（防重复）
- **不加来源角标**（用户 2026-11-26 明确）：题干与答案里不出现 `[1]` 这类编号
- 数据照存：`quizzes.source_chunk_ids` / `source_pages` / `source_file_id` / `knowledge_point_id`
- `max_tokens` 1000 → **2000**，prompt 末尾补「只返回 JSON，不要任何解释」
- 截断单独记日志（命中 `finish_reason == 'length'` 或 JSON 解析失败且尾部不是 `}`），供后续判断要不要拆两次调用

---

## 5. 前端

- 生成表单在「数量 / 难度 / 来源」之外，加**资料多选**（列出本笔记本该来源下的文件，默认全选；禁选没有向量的文件并说明原因）
- 可选「方向」输入框（`topic`），留空则按整份资料覆盖
- 套卡详情页显示这套覆盖的知识点（章节 + 短语），**不显示页码角标**

---

## 6. 迁移 018（加法）

- 建 `quiz_set_knowledge_points`
- `quizzes.knowledge_point_id UUID NULL`（FK，`ON DELETE SET NULL`）
- `quizzes.source_file_id UUID NULL`（FK）
- `quiz_sets.source_file_ids JSONB NULL`（这次选了哪几份，供卡片显示与复现）
- **老数据一律留空**：现有 14 道归档旧题的 `knowledge_point_id` / `source_file_id` 就是 NULL，不回填、不猜来源

不删任何列。

---

## 7. 明确不做

- **不支持课件 + 试卷混选**（两条流程完全不同：课件走"提炼→生成"，试卷走"读卷→仿写"；混选留到以后，格式改成 `source: []` 即可）
- 自适应难度（C²）
- 按知识点筛选 / 重练
- 题目导出、视频

---

## 8. 已定的方向（不再讨论）

| 问题 | 决定 |
|---|---|
| 知识点粒度 | **一题一点**；同一知识点最多出 2 题 |
| 课件/试卷混选 | **不支持** |
| `max_tokens` | **2000**，同时记录截断 |
| 来源角标 | **不显示**（数据照存） |
