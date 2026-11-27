# Q2 施工单：文件级知识点（懒提炼 + 缓存）

> 2026-11-27。上游：`docs/plan-q-side.md` v3.2 §2。前置：Q0（判卷口径）已合并。
> 迁移编号：**025**（024 被 Q0 占用）。

---

## 1. 目标

**一份资料提炼一次、覆盖全文（受批次上限约束）、跨套复用、可展示。**

现状：每套卡对每份文件按页码抽 5 段（`SAMPLED_SEGMENTS = 5`），只提炼那 5 段 → 57 页课件是 5/58 块；每套卡重算一次；用户看不到清单。

---

## 2. 数据（迁移 025，纯加法）

```sql
CREATE TABLE IF NOT EXISTS file_knowledge_extractions (
    file_id        uuid PRIMARY KEY REFERENCES files(id) ON DELETE CASCADE,
    status         varchar(16) NOT NULL,   -- ok / no_text_layer / failed
    extracted_at   timestamptz,
    batch_total    smallint NOT NULL DEFAULT 0,
    batch_done     smallint NOT NULL DEFAULT 0,
    truncated      boolean NOT NULL DEFAULT false,
    error_message  text
);

CREATE TABLE IF NOT EXISTS file_knowledge_points (
    id            uuid PRIMARY KEY,
    file_id       uuid NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    point_key     varchar(200) NOT NULL,   -- 归一化名，去重用
    point         varchar(200) NOT NULL,   -- 原始名
    section_idx   integer,                 -- 有节时填
    page          integer,                 -- PDF 有页码时填
    order_index   integer NOT NULL,        -- 文档序，出题按它挑
    created_at    timestamptz NOT NULL,
    UNIQUE (file_id, point_key)
);
CREATE INDEX IF NOT EXISTS ix_file_knowledge_points_file
    ON file_knowledge_points (file_id, order_index);
```

**为什么 `point_key` 单独一列**：去重靠它；`point` 保留原始写法用于展示。

---

## 3. 核心模块：`services/file_points_service.py`

### 3.1 入口

```
async def ensure_file_points(file_id, *, deadline_at) -> list[dict] | None
```

- 先查 `file_knowledge_extractions`
  - `status='ok'` → 读 `file_knowledge_points`，返回
  - `status='no_text_layer'` → 返回 `[]`（终态，不再试）
  - `status='failed'` 且 `error_message` 标记为「不可自动重试」→ 返回 `None`
  - 无记录 / 可重试 → 走提炼
- 返回 `None` 表示「拿不到」→ 调用方退回抽样路径

### 3.2 分批 `_plan_batches(file_id, chunks)`

| 情况 | 规则 |
|---|---|
| 有 `section_idx` | 按 `(section_idx)` 分组，相邻节按文档序合并到约 4000 字 |
| 无节 | 按 `chunk_index` 顺序累计到约 4000 字 |

- 每批不跨 **10 批**上限；超出截断并置 `truncated=true`
- 切点落在块边界
- 返回 `[(batch_no, [chunk...])]`

### 3.3 提炼一批

复用现有 `_extract_knowledge_points` 的 prompt 与解析（`_normalize_points` 的编号定位那套），但：

- 输入是一批块（不是 5 段抽样的结果）
- 要求返回 `{"knowledge_points": [{"fragment": n, "point": "...", "chapter": "..."}]}`
- `chapter` 优先取该块的 `heading_path`（S1/S3 已落库），拿不到才用模型给的

### 3.4 写入（幂等）

- `INSERT ... ON CONFLICT (file_id, point_key) DO NOTHING`
- 整份文件写完后更新 `file_knowledge_extractions`（`status='ok'`、`batch_done`、`truncated`）
- **重跑**：先删该文件旧行再写（或靠 DO NOTHING 收敛），保证连跑两次条目集合一致

### 3.5 并发

```
EXTRACT_CONCURRENCY = 3        # 全局 asyncio.Semaphore
```

- 全局信号量，**不是**"每请求内部取 min"
- 每文件预算 `_EXTRACT_BUDGET_S = 120s`；整批兜底 300s
- 某文件超时/失败：只影响它自己

### 3.6 失败分类

| 原因 | 写什么 |
|---|---|
| 该文件没有可用文字块 | `status='no_text_layer'`（终态） |
| 超时 | `status='failed'` + 可重试标记 |
| 模型回坏 JSON / 空正文 | 可重试；**连续 2 次**失败后标「不可自动重试」 |
| 5xx / 429 | 走 `call_with_policy` 的退避；用尽后按上一行 |

---

## 4. 接线：出题时用清单

### 4.1 `quiz_generation_service.prepare_quiz_sources`

- 选中文件的清单：并行走 `ensure_file_points`（受全局信号量）
- **拿到清单的文件**：用清单里的点，不再抽样提炼
- **拿不到的文件**：该文件退回现有抽样提炼（今天的路径），并记 `file_points_unavailable`
- 提示：一个套卡里可能有"有的文件有清单、有的没有"，按文件各自决定

### 4.2 复制进按套卡的表

- 把文件级点批量 `INSERT INTO quiz_set_knowledge_points`（带 `file_id` / `section_idx` / `page` / `chapter`）
- **不改 `quizzes.knowledge_point_id` 的外键**，下游 JOIN 一行不改

### 4.3 抽样降级

`sample_chunks` 保留，但只用于「给这道题选哪段原文当证据」，不再决定知识点。

---

## 5. 展示

- `GET /api/notebooks/{notebook_id}/files/{file_id}/knowledge-points`
  → `{"status": "ok", "truncated": false, "points": [{"point", "chapter", "page"}]}`
  → 归属校验与 `GET …/raw` 同一条（非本人/不在本笔记本一律 404）
- 前端：详情页折叠区「这份资料的知识点（N）」；`truncated` 显示「仅前 10 批」；`no_text_layer` 显示「这份资料没有可提取的文字」
- 出题卡片：检测到需现场提炼时显示「正在整理这份资料的知识点（1/3）」

---

## 6. 验收

| # | 用例 | 断言 | 改前 |
|---|---|---|---|
| 1 | 同一份 57 页课件出两套题 | 第一套落库条目 ≥ 9；第二套**无新的提炼调用**（`quiz_llm_call` 无该 stage） | 每套都有提炼调用（红） |
| 2 | 覆盖率 | 清单的 `page` 覆盖全文范围（不是只有前几页） | 只有 5 段（红） |
| 3 | 幂等 | 同一文件连跑两次，条目集合一致 | — |
| 4 | 并发 | 5 个文件同时首次出题，总耗时 < 串行 1/2；一个注入超时不影响其余 | — |
| 5 | 竞态 | 两个请求同时首次用同一文件 → 不报错、无重复行 | — |
| 6 | 扫描件 | `status='no_text_layer'`、不报错、退回抽样 | — |
| 7 | 兜底 | 提炼两次都失败 → 本套照常出题（走抽样）+ 卡片有原因 | — |
| 8 | 不回归 | 两套测试全绿（442 / 203） | — |

---

## 7. 边界

- 不做离线作业表 / 第二个 worker
- 不做 OCR / 视觉理解 / 跨文件知识图谱
- 不改 `quizzes.knowledge_point_id` 的外键
- 不碰 `parsers/`（S 线）
- 不新增依赖
- 所有模型调用走 `llm/chat.py`，带 `deadline_at`

---

## 8. 提交顺序

1. **c1** 迁移 025 + `models.py`（两张表）
2. **c2** `file_points_service`：分批 + 提炼 + 写入 + 失败分类（纯单测，替身模型）
3. **c3** 接线 `prepare_quiz_sources`（清单优先、退回抽样、复制进套卡表）
4. **c4** 接口 `GET …/knowledge-points` + 用例
5. **c5** 前端：卡片状态 + 详情折叠区 + 用例
6. **c6** 真实语料取证脚本（57 页课件 / 441 页教材 / 一份无结构 PDF）
