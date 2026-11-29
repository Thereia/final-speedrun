# Q2 施工单：文件级知识点（懒提炼 + 缓存）

> 2026-11-27。上游：`docs/archive/plan-q-side.md` v3.2 §2。前置：Q0（判卷口径）已合并。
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
    status         varchar(16) NOT NULL,   -- ok / empty / no_text_layer / failed / gave_up
    extracted_at   timestamptz,
    batch_total    smallint NOT NULL DEFAULT 0,
    batch_done     smallint NOT NULL DEFAULT 0,   -- 每批完成后更新，供卡片进度
    truncated      boolean NOT NULL DEFAULT false,
    retry_count    smallint NOT NULL DEFAULT 0,   -- 连续失败次数，>=2 转 gave_up
    error_message  text
);

CREATE TABLE IF NOT EXISTS file_knowledge_points (
    id            uuid PRIMARY KEY,
    file_id       uuid NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    point_key     varchar(200) NOT NULL,   -- 归一化名，去重用
    point         varchar(200) NOT NULL,   -- 原始名
    chapter       varchar(200) NOT NULL DEFAULT '未标注',
    section_idx   integer,                 -- 有节时填
    section_key   integer GENERATED ALWAYS AS (COALESCE(section_idx, -1)) STORED,
    page          integer,                 -- PDF 有页码时填
    order_index   integer NOT NULL,        -- 文档序，出题按它挑
    created_at    timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_file_knowledge_points_file
    ON file_knowledge_points (file_id, order_index);
CREATE UNIQUE INDEX IF NOT EXISTS uq_file_knowledge_points_file_section_key
    ON file_knowledge_points (file_id, section_key, point_key);
```

**为什么 `point_key` 单独一列**：去重靠它；`point` 保留原始写法用于展示。

**为什么唯一键带 `section_idx`（用 `section_key` 把 NULL 当 -1 参与）**：
`(file_id, point_key)` 会把「React（前端框架）」与「ReAct（agent 范式）」这类**同形
不同义**的概念归一化后合并，后一条静默消失。带上节号之后，只要不在同一节就各留一条。
代价：同一概念在 ch3/ch4 都讲时存两条（清单里看起来重复），这比丢知识点轻。
不用 `NULLS NOT DISTINCT`：那是整套索引的口径开关，且 `ON CONFLICT` 的推断目标写成
生成列最直白。

**为什么有 `chapter` 列**：§3.3 要求它优先取块的 `heading_path`，§4.2 要求复制进套卡
表时带上它——两件事都得在提炼时记下来，事后 join 块表猜不到「没有节」的格式。

---

## 3. 核心模块：`services/file_points_service.py`

### 3.1 入口

```
async def ensure_file_points(file_id, *, deadline_at) -> list[dict] | None
```

- 先查 `file_knowledge_extractions`
  - `status='ok'` → 读 `file_knowledge_points`，返回
  - `status='no_text_layer'` → 返回 `[]`（终态，不再试）
  - `status='empty'`（有文字但提炼出 0 点）→ **终态，直接 `None`，不重试**
  - `status='failed'` → `retry_count < 2` 时重试，否则返回 `None`
  - `status='gave_up'` → 直接返回 `None`
  - `status='ok'` 但**行数 = 0** → 视为异常残留，按 `empty` 处理
  - 无记录 → 走提炼
- **返回 `None` 一律表示「拿不到」，调用方退回抽样**；绝不返回空列表冒充成功
- 提炼成功但 0 个点 → 写 `status='empty'`，**不写 `ok`、不加 `retry_count`**

**为什么 `empty` 不重试**：同样输入、同样温度，模型第二次回空数组的概率极高，重试只是
白花钱。它在读侧与 `gave_up` 结论相同（拿不到），区别只在「为什么」——所以界面文案要
看 `status`。`retry_count` 记的是**连续失败次数**，空清单不是失败，不能算进去（否则
「两次都是空」会被说成「连续两次没整理成功」）。

### 3.2 分批 `_plan_batches(file_id, chunks)`

| 情况 | 规则 |
|---|---|
| 有 `section_idx` | 按 `(section_idx)` 分组，相邻节按文档序合并到约 4000 字 |
| 无节 | 按 `chunk_index` 顺序累计到约 4000 字 |

- 每批不跨 **10 批**上限；超出截断并置 `truncated=true`
- 切点落在块边界
- 返回 `[(batch_no, [chunk...])]`

### 3.3 提炼一批

复用 `_extract_knowledge_points` 的 prompt 与解析，**但必须新写 `_normalize_file_points`，不能直接调 `_normalize_points`**：

- **上限按批算，不按单元算**：每批最多 `POINTS_PER_BATCH = 6` 个点；整份文件最多 `POINTS_PER_FILE = 40` 个点
- **超上限时在片段之间轮流取**（先每片段一条，再回头发第二条），不是按顺序砍尾巴：
  一批 6 个片段、每片段 2 个点时，砍尾巴会让 6 条全来自前 3 个片段，真实语料上就是
  「6 块的 PDF 只覆盖第 1..3 页」——正是 §6-2 要修的「只有前几页」。上限不变，变的只是留哪几条
- **禁止沿用 `POINTS_PER_EXCERPT = 2` 的单元封顶**：`_normalize_points` 的 `_unit_key` 在无节路径是 `(file_id, page)`，文件级批次跨多页甚至无页码，套用它会把一整批（甚至整份文件）压到 2 个点
- 批内去重的键是 `(section_idx, point_key)`，**不是** `point_key`：同一节说两遍是重复，而「React」在 3 节、「ReAct」在 5 节是两个概念

其余不变：

- 输入是一批块（不是 5 段抽样的结果）
- 要求返回 `{"knowledge_points": [{"fragment": n, "point": "...", "chapter": "..."}]}`
- `chapter` 优先取该块的 `heading_path`（S1/S3 已落库），拿不到才用模型给的

### 3.4 写入（幂等）

- `INSERT ... ON CONFLICT (file_id, section_key, point_key) DO NOTHING`
- **跨节同名各留一条**（唯一键带节号）：同一个概念在两节出现时存两条，各带自己的
  `section_idx` / `page` / `chapter`。**不做「只留第一次出现」的合并**：那样会把
  「React」与「ReAct」这类同形不同义的概念静默吃掉。清单里看起来重复是可接受的代价
- 同一节内重复出现的才收敛（一个批并了多个小节时会出现）
- 每批写完后更新 `batch_done`；整份写完后更新 `status`、`truncated`、`extracted_at`
- **重跑**：单事务里先 `DELETE ... WHERE file_id=:f` 再写，保证连跑两次条目集合一致；`ON CONFLICT` 只作并发兜底

### 3.5 并发

```
EXTRACT_CONCURRENCY = 3        # 全局 asyncio.Semaphore
```

- 全局信号量，**不是**"每请求内部取 min"；fan-out 写在 `prepare_quiz_sources` 内：对选中文件 `asyncio.gather(*[ensure_file_points(f, deadline_at=...) ...], return_exceptions=True)`，由信号量封顶
- **预算用 `deadline_at` 逐层下传，不用 `asyncio.wait_for`**：

```
worker._prepare_sources → prepare_quiz_sources(deadline_at = monotonic() + 300)
   → ensure_file_points(deadline_at=同一个)
      → 每批 _extract_knowledge_points(deadline_at = min(整批deadline, monotonic() + 120))
```

  `call_with_policy` 已按 `deadline_at` 收敛并抛 `DeadlineExceeded`，穿下去就自然成立；`wait_for` 会与外层预算打架，不要用
- 某文件超时/失败：只影响它自己（`gather(return_exceptions=True)`）

### 3.6 失败分类

| 原因 | 写什么 |
|---|---|
| 该文件没有可用文字块 | `status='no_text_layer'`（终态） |
| 超时 | `status='failed'` + 可重试标记 |
| 模型回坏 JSON / 空正文 | `retry_count += 1`；**`retry_count >= 2` 转 `status='gave_up'`** |
| 模型好好回了但 0 个点 | `status='empty'`（终态，不重试、不加 `retry_count`） |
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
- **跨文件不去重**：A 文件有「React」、B 文件有「ReAct」时各进一条。按归一化名去重会把
  B 的那条挤掉，是跨文件的错误合并。复制时只用 `(file_id, section_idx, point)` 跳过
  「这张套卡已经有的那一条」，那是补缺额重跑时的幂等，不是语义去重
- 真出了两道考察同一概念的题，靠现有的「题干归一化查重」兜底（命中就重问一次）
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
| 4 | 并发 | 用**注入延迟的替身模型**断言：5 个文件首次提炼时，同时处于提炼中的文件数 **≤ 3 且 > 1**；一个注入超时不影响其余落库 | 今天串行（红） |
| 5 | 竞态 | 两个请求同时首次用同一文件 → 不报错、无重复行 | — |
| 6 | 扫描件 | `status='no_text_layer'`、不报错、退回抽样 | — |
| 7 | 兜底 | 提炼两次都失败 → `status='gave_up'`，本套照常出题（走抽样）+ 卡片有原因 | — |
| 7b | 有文字但 0 点 | 模型返回空列表 → `status='empty'`（不是 `ok`）、本套退回抽样；**第二次不再调模型** | — |
| 7c | 空残留 | `status='ok'` 但 0 行 → 按 `empty` 处理，不直接当成功 | — |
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
