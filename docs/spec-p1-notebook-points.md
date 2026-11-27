# P1 施工单：知识点升到笔记本级

> 2026-11-27。上游决策：`docs/plan-q-side.md` 之后的三轮讨论（探针 `docs/probe-exam-split.md`）。
> 迁移编号：**026**（024 判卷口径、025 文件级知识点）。

---

## 0. 一句话

**知识点从"文件所有"改成"笔记本所有"。** 文件只是知识点的**证据来源**之一，不再拥有知识点。

---

## 1. 现在是什么样（要改掉的）

| | 现状 |
|---|---|
| 知识点归属 | `file_knowledge_points(file_id, point_key, ...)` —— 一份文件一套 |
| 后果 1 | 两份课件都讲"进程调度" → 两条记录，互不相认 |
| 后果 2 | 出题只能按文件出，勾 3 份课件就是 3 套独立的点 |
| 后果 3 | 试卷没有知识点（它不落点），两边无法对齐 |
| 提炼状态 | `file_knowledge_extractions(file_id)` —— 只有文件维度 |

---

## 2. 目标数据模型

### 2.1 新表 `notebook_knowledge_points`（知识点本体）

```
id            uuid    PK
notebook_id   uuid    NOT NULL  → notebooks(id) ON DELETE CASCADE
point_key     varchar(200) NOT NULL   -- 归一化名，判重键
name          varchar(200) NOT NULL   -- 原始名，展示用
first_seen_at timestamptz NOT NULL
created_at    timestamptz NOT NULL
UNIQUE (notebook_id, point_key)
```

**为什么 `name` 和 `point_key` 两个**：判重靠归一化（去空白标点、全角转半角、小写），展示要保留原始写法。归一化函数**复用** `services/answer_text.py` 的内核，新增 `normalize_point_name`（只做归一化，不剥题号）。

### 2.2 新表 `knowledge_point_evidence`（这个点在哪出现过）

```
id                uuid   PK
point_id          uuid   NOT NULL → notebook_knowledge_points(id) ON DELETE CASCADE
chunk_id          uuid   NULL     → chunks(id) ON DELETE CASCADE
exam_question_id  uuid   NULL     → exam_questions(id) ON DELETE CASCADE   -- P2 才有值
created_at        timestamptz NOT NULL
CHECK (chunk_id IS NOT NULL) <> (exam_question_id IS NOT NULL)
UNIQUE (point_id, chunk_id)
UNIQUE (point_id, exam_question_id)
```

**硬约束**：一条证据**恰好**指向一个块**或**一道题。

**注意 `chunk_id` 的级联删除**：S4 老数据重切会删旧块 → 证据跟着消失 → 点变孤儿。这不是 bug，是维护任务本来要处理的事（见 §7.3）。

### 2.3 改造 `file_knowledge_extractions` → `notebook_knowledge_extractions`

**主键从 `file_id` 变成 `(notebook_id, file_id)`**，其余列沿用 025 的：

```
notebook_id   uuid  NOT NULL
file_id       uuid  NOT NULL
status        varchar(16)   -- ok / empty / no_text_layer / failed / gave_up
batch_total   smallint
batch_done    smallint
truncated     boolean
retry_count   smallint
extracted_at  timestamptz
error_message text
PRIMARY KEY (notebook_id, file_id)
```

**为什么必须带笔记本**：同一份文件在「编译原理」和「期末复习」两本笔记本里要各提炼一次，只用 `file_id` 记状态会串。提炼结果的块版本（判断"块被重切过要重提"）用 `files.chunker_version` 比对，不新增列。

### 2.4 `quiz_set_knowledge_points` 瘦身

```
现在：set_id, file_id, page, section_idx, chapter, point, created_at
改成：set_id, point_id（→ notebook_knowledge_points）, created_at
```

- `quizzes.knowledge_point_id` 的外键**不动**，仍指向这张表
- 名字、页码、节号、章节**全部从 `point_id` + 证据推导**，不再存副本

### 2.5 删表

`DROP TABLE file_knowledge_points`（数据先搬到新表，见 §6）。

---

## 3. 提炼流程（改哪几处）

### 3.1 入口

`services/file_points_service.py` 改造：

- `ensure_file_points(file_id, notebook_id, *, deadline_at)` —— 参数加笔记本
- 读 `notebook_knowledge_extractions(notebook_id, file_id)`
- 写：先写 `notebook_knowledge_points`（同名合并），再写 `knowledge_point_evidence`
- **不再返回"点清单"**，改返回 `(status, points)`，其中 points 是本文件贡献的点 id

### 3.2 幂等（重跑同一份文件）

```
单事务内：
  1. DELETE FROM knowledge_point_evidence
       WHERE chunk_id IN (SELECT id FROM chunks WHERE file_id=:f)
  2. 重新提炼 → INSERT 点（ON CONFLICT (notebook_id, point_key) DO NOTHING）
  3. INSERT 证据（ON CONFLICT DO NOTHING）
  4. GC：DELETE FROM notebook_knowledge_points
         WHERE notebook_id=:n AND id NOT IN (SELECT point_id FROM knowledge_point_evidence)
  5. 更新 notebook_knowledge_extractions
```

**第 4 步是新增的**：点没有证据就删。否则重跑之后旧点会永远留在库里。

### 3.3 出题时怎么读

`prepare_quiz_sources` 的三条路径（有节 / 无节 / 试卷）改成：

```
① 对选中文件逐个 ensure_file_points(notebook_id, file_id)
② 汇总这批文件贡献的点 → 这些是"本次可考的点"
③ 按节配额时：从证据里取 chunk.section_idx（一个点可能有多块，取第一节）
④ 复制进 quiz_set_knowledge_points（只写 set_id + point_id）
```

**必须保留的现有行为**（不许改）：

- 勾选校验的五重条件（属于本笔记本、已启用、类型匹配、有向量、题型合法）
- 免勾选时用该笔记本该来源下全部可用文件
- 按节等距、每节 ≤2 题、每点 ≤2 题
- 拿不到知识点 → 退回按套抽样提炼（老路径）

---

## 4. 接口变化

`GET /api/notebooks/{id}/files/{file_id}/knowledge-points`

- 语义改成：**这份文件贡献了哪些知识点**（通过证据反查）
- 响应字段不变（`point` / `chapter` / `page`），`chapter` 从证据块的 `heading_path` 取
- 新增 `shared: true|false`：这个点是否也被本笔记本其他文件贡献（用户能看出"这是公共概念"）

---

## 5. 迁移 026

按顺序（全部在 `backend/migrations/026_notebook_knowledge_points.py`，可重复执行）：

1. 建 `notebook_knowledge_points`
2. 建 `knowledge_point_evidence`
3. **数据搬运**：对每个已有的 `file_knowledge_points` 行
   - 找到它所属文件的每个所属笔记本（`notebook_files`）
   - 按 `normalize_point_name(point)` 合并进 `notebook_knowledge_points`
   - 用它的 `(file_id, section_idx, page)` 找回那个块（`chunks`），写证据
   - **找不到块的（老数据可能没有）** → 跳过并计数，记日志，不阻断迁移
4. 建 `notebook_knowledge_extractions`，从 `file_knowledge_extractions` 按"文件所属笔记本"展开复制
5. `quiz_set_knowledge_points`：加 `point_id` 列，回填（老行按 `set_id + 归一化名字` 匹配新点），再考虑删旧列（**本单只加不删**，删列留到下一单）
6. `DROP TABLE file_knowledge_points`

**回填的可对账数字**（验收要用）：迁移前 `file_knowledge_points` 的行数、迁移后新点的行数、证据行数、跳过的行数。

---

## 6. 验收

| # | 用例 | 断言 |
|---|---|---|
| 1 | 两份课件都含"进程调度" | 笔记本里**只有 1 条**；证据 **2 条**，指向两个不同文件 |
| 2 | 出题勾选这两份课件 | 题目能跨文件取材（`source_file_ids` 有两个） |
| 3 | 同一文件在两本笔记本 | 两本各有一份点；状态表两行 |
| 4 | 重跑提炼 | 点集合与证据集合**不变**（幂等）；无孤儿点 |
| 5 | 点失去所有证据 | 被 GC 删掉（构造：删块后重跑） |
| 6 | 迁移 | 行数对账：搬运行数 = 新证据行数；跳过行数有日志 |
| 7 | 不回归 | 两套测试全绿（456 / 236）；前端 366 |
| 8 | **改前红** | 现有"两份课件同名概念"用例在改前是 2 条 → 改后 1 条 |

---

## 7. 风险与回滚

### 7.1 主要风险

| 风险 | 处置 |
|---|---|
| 迁移丢数据 | 迁移前把 `file_knowledge_points` 整表导出到 `docs/migration-026-backup/`（JSON），并给出恢复脚本 |
| 点被过度合并（跨课程同名） | 唯一范围限在笔记本内；不同笔记本不合并 |
| 出题取节变慢 | 证据 → 块的 JOIN 加索引 `(point_id)`；实测要点 |
| `quiz_set_knowledge_points` 双写期 | 本单加列不删列，新旧并存一版；读路径只读新列 |

### 7.2 回滚

- 迁移可逆脚本 `026_rollback.py`：重建 `file_knowledge_points` 并从备份恢复
- 代码回滚：本单改动集中在 `file_points_service` / `prepare_quiz_sources`，revert 即可

### 7.3 与 S4 的关系

S4 重切会删旧块 → 证据级联删除。**S4 之后必须对受影响的笔记本重跑提炼**，否则点会变孤儿。这条写进 S4 的施工单，不在本单实现。

---

## 8. 提交顺序

| 提交 | 内容 |
|---|---|
| c1 | 迁移 026（两张新表 + 状态表改造）+ 备份导出 |
| c2 | `normalize_point_name` + 服务层改成写笔记本级 |
| c3 | 出题读新表（三条路径）+ 复制进套卡 |
| c4 | 接口语义切换（贡献视图 + `shared`） |
| c5 | 数据搬运与对账脚本 |
| c6 | 取证：两份课件同名点合并、跨文件取材、幂等 |

---

## 9. 不做

- 试卷题库（P2）
- 试卷标知识点（P2）
- 问答按勾选资料限定（P3）
- 判分改序号（P4）
- 删除 `quiz_set_knowledge_points` 的旧列（下一单）
