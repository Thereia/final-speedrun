# 试题集（quiz set）设计 · 概要

> 状态：**已实现**（2026-11-25）。016 迁移已在共享库执行；017 清理待新结构跑稳后单独做。
> 真链路已验证：点生成 → 8.5s 出 1 题 → 灰卡变完成卡 → 进详情页答题 → 统计更新。
> 本文定的是形态（实体、状态、接口、界面规则）；实现细节以代码为准。

---

## 1. 要解决的问题

现在题目直接挂在笔记本上，一次生成产出 N 道散题，带来三个已实测的毛病：

| 现状 | 后果（有实测） |
|---|---|
| 生成进度只活在前端内存 | 刷新页面就丢，回来只剩「还没有题目」 |
| 一次生成里有一道失败，整批置 failed | `medium × 2` 实测 1 成 1 败，成功那道也看不见 |
| 产物区是散题列表 | 看不到「这是一套什么题」 |

目标：**产物区只出现「试题集」卡片**，题目是卡片里的内容。

---

## 2. 实体

### 2.1 试题集（唯一产物实体）

| 字段 | 说明 |
|---|---|
| `id` | |
| `notebook_id` / `user_id` | 归属；笔记本删除时级联 |
| `title` | 自动生成（如「课件自测 · 11-25 22:03」），**可编辑** |
| `source` | `material` / `past_exam`（原来两张表的那点差异收敛到这里） |
| `difficulty` | 本次出题的目标难度 |
| `requested_count` / `generated_count` / `failed_count` | 计数，用于卡片文案与 `partial` 判定。`generated_count` 是**缓存**（判据与读路径都用 `COUNT(quizzes)`）；`failed_count` 只数「这一次跑失败了几道」，认领时归零 |
| `status` | 见 §3 |
| `origin` | `generated`（LLM 出的）/ `cloned`（重练复制出来的） |
| `error_message` | 最后一条失败原因（给用户看的短句） |
| `auto_retries_used` | 已自动重试次数 |
| `created_at` / `started_at` / `completed_at` | |

**取代** `quiz_generation_job`：两者字段与生命周期重叠，留一份即可（避免状态写两处而不一致）。

### 2.2 题目（合并成一张 `quizzes`）

`material_quiz` + `past_exam_quiz` → **一张 `quizzes`**：

| 字段 | 说明 |
|---|---|
| `id` | |
| `set_id` | **必填**，指向试题集 |
| `question` / `correct_answer` / `options` / `difficulty` | 沿用 |
| `source_chunk_ids` / `source_pages` | 出处（现在恒为 NULL，接线后才有值） |

原 `exam_name` 收敛为试题集上的 `source` + `title`（"按 2023 期末卷仿写"这类语义由 title 表达）。

### 2.3 做题历史（连带改动，成本最大的一块）

`user_quiz_history` 现在是 `material_quiz_id` / `past_exam_quiz_id` 两个可空 FK + `CHECK(恰好一个非空)`。
合表后改为：

- `quiz_id`（单 FK）
- `set_id`（冗余但保留：按套统计正确率是 C² 的输入，避免每次 JOIN）

统计 SQL 里所有 `COALESCE(material_quiz_id, past_exam_quiz_id)` 都要换掉；API 的 `quiz_type` 参数可保留作兼容，但内部不再按两表分支。

---

## 3. 状态机

```
pending ──worker 接手──> running ──┬─ generated == requested ─> completed
                                   ├─ 0 < generated < requested ─> partial
                                   └─ generated == 0 ─────────> failed

partial / failed / interrupted ──用户点「重试」──> running
failed ──自动重试（立刻，最多 1 次）──> running

running ──租约 10 分钟内没有心跳──> interrupted（由启动扫描判定，管线自己写不出来）
```

**三态的判定口径（写死，不留解释空间）**：

| 状态 | 条件 |
|---|---|
| `completed` | `COUNT(quizzes) == requested_count` |
| `partial` | `0 < COUNT(quizzes) < requested_count` |
| `failed` | `COUNT(quizzes) == 0` |

判据是**产物行数**，不是 `generated_count` 列：那一列在题落库之后才写，崩溃窗口里
是陈旧的（「题已写、计数未写」）。列留着只当缓存，三个终态写入口
（`finish` / `finish_satisfied` / `reclaim_expired`）会把它刷成真值。读路径同样不信
列：列表与详情返回的 `generated_count` 都由 `COUNT(quizzes)` 现算。

`failed_count` **不是**派生值，也不表示「还差几道」：它只数「这一次跑失败了几道」，
认领时归零。缺额由卡片上的 `已生成 x/y` 与 `error_message` 表达。

**允许的迁移（集中在一个 `transition()` 里，条件 UPDATE）**：

| 前态 | 后态 | 触发 |
|---|---|---|
| `pending` | `running` | worker 接手 |
| `running` | `completed` / `partial` / `failed` | 管线收尾 |
| `failed` | `running` | 自动重试（`auto_retries_used < 1`）或用户点重试 |
| `partial` | `running` | 用户点「补全失败的题」 |
| `interrupted` | `running` | 用户点重试 |
| `running` | `interrupted` | 启动扫描发现超租约 |

除上表外一律拒绝（`transition` 返回 false，不抛异常也不静默改）。

| 状态 | 卡片 | 可做的操作 |
|---|---|---|
| `pending` / `running` | 灰卡 + `已生成 x/y` | 无（不阻塞用户做别的事） |
| `completed` | 正常卡：标题 · N 题 · 难度 · 时间 | 打开、改名、重练、删除 |
| `partial` | 正常卡 + 「y 道失败」标记 | 同上 + 补全失败的题 |
| `failed` | 失败卡 + 原因短句 | 重试、改名、删除 |
| `interrupted` | 失败卡 + 「上次生成中断」 | 重试、删除 |

**状态只有一个写入点**：一个集中函数用条件 UPDATE（`WHERE status = ANY(允许的前态)`）完成迁移，
不允许 worker 里各处 `session.add(status=...)` 各改各的——那是现在 `quiz_generation_job` 的毛病。

**`interrupted` 只能由扫描得出**（进程被杀时管线没机会写），所以需要：
1. 常驻轮询器（现在 `worker.start()` 没在 `main.py` 启动）
2. 启动时扫描：租约 10 分钟没心跳的 `running` → `interrupted`，并写 `error_message="上次生成中断"`
   - 扫描只看"确实超租约"的行；没超租约的 `running` 保持不动（可能是另一个进程在跑）
3. 用户点重试时按普通 `failed → running` 处理，不需要区分来源

---

## 4. 接口形状

沿用 `/api` 前缀与现有鉴权。

```
GET    /api/quiz-sets?notebook_id=         列表（产物区唯一数据源）
POST   /api/quiz-sets                      创建 + 立刻返回 pending 实体（不等生成）
GET    /api/quiz-sets/{id}                 详情（含题目列表、按套统计）
PATCH  /api/quiz-sets/{id}                 改标题
POST   /api/quiz-sets/{id}/fill-failures   补全失败的题（partial / failed / interrupted 可用）
POST   /api/quiz-sets/{id}/duplicate       重练：复制题目为新套卡，不调 LLM
DELETE /api/quiz-sets/{id}                 删除
```

**两个动作端点为什么分开**（用户 2026-11-25 明确）：

- 「重新出题」= 用户再点一次出题按钮（`POST /api/quiz-sets`），不是在这张卡上做
- 「补全失败的题」= `fill-failures`，只补**空着的位置**（`quizzes.slot` 里 `0 … requested_count-1` 没被占的那些，见 `QuizSetService.free_slots`），已成功的题不重出
- 「重练同一套」= `duplicate`，复制现有题目成新套卡，不调 LLM，历史各自独立

**创建失败的错误码**：

| 码 | 场景 |
|---|---|
| 400 | 参数非法（`requested_count` 越界 1–50、`source`/`difficulty` 不在枚举） |
| 403 | 无权访问该笔记本 |
| 404 | 笔记本不存在 |
| 201 | 成功，返回 `status=pending` 的实体 |

- `POST /api/quiz-sets` 返回后**实体已落库且 status=pending**，前端立刻能渲染灰卡。
- 做题仍走 `POST /api/notebooks/{id}/quizzes/{qid}/submit`（`quiz_type` 参数保留兼容，内部不再分支）。
- 全局做题历史 `GET /api/user/quiz-history` 形状不变，只是内部口径改单表。

**明确不做**：进度推送（SSE/WebSocket）。前端 2 秒轮询列表即可，和现在一致。

---

## 5. 界面

### 5.1 产物区

只渲染套卡，不再有独立的「题目生成中」进度块。四条数据驱动：

- 灰卡（`pending/running`）：标题占位「正在生成…」+ `x/y`
- 正常卡（`completed`）：`标题 · N 题 · 难度 · MM-DD HH:mm`
- 部分失败卡（`partial`）：正常卡 + 红字「y 道失败」
- 失败卡（`failed` / `interrupted`）：原因 + 「重试」
- 视频占位那条**保留**（视频功能未做）

### 5.2 试题集页（新页面）

路由 `/quiz-sets/:id`：标题（可改）+ 这套的正确率 + 题目列表 + 逐题作答（选择题点选项、填空题输入）。
作答结果沿用现有 submit 返回（对错、标准答案、第几次）。

---

## 6. 迁移

**016**（加法，可重复执行，一次提交）：

1. 建 `quiz_sets`
2. 建 `quizzes`，把两张旧表的行搬过来（`source` 由来源表决定）
3. 旧行补一个「迁移归档」试题集（`title='迁移归档 · 旧题目'`, `origin='generated'`, `status='completed'`），把搬过来的题都挂上去
4. `user_quiz_history` 加 `quiz_id` / `set_id`，按旧的两个 FK 回填
5. **旧表与旧列全部保留**（`material_quiz` / `past_exam_quiz` / 两个旧 FK 列）

**017**（清理，单独一次提交，等新结构跑稳后再执行）：

- 删 `material_quiz` / `past_exam_quiz`
- 删 `user_quiz_history.material_quiz_id` / `past_exam_quiz_id`
- 删 `quiz_generation_job`

**回滚策略**：不引入运行时特性开关（本项目单人开发、数据量小，开关会让读写路径分叉、更容易出错）。
016 是纯加法，出问题时把应用回滚到旧提交即可——旧代码读旧表，数据仍在。
017 只在「新结构跑通并观察一段时间」后执行，执行前先 `pg_dump`。

## 7. 自动重试的边界

用户确认「轮询失败的实体并重新生成」。为避免烧额度：

- 自动重试**立刻**触发（不退避），**最多 1 次**，只对 `failed` 生效（`partial` 不自动重试，等用户决定要不要补）
- 只补**空着的位置**（`quizzes.slot` 的补集），成功的题不重出；「还缺几道」不来自任何计数列
- 超过上限标 `failed`，改由用户点「重试」
- 自动重试解决不了「JSON 被 `max_tokens=1000` 截断」这类根因，那是出题流程问题，另议
- 每次重试写一条日志（第几次、补了几道、失败原因），供事后分析

---

## 8. 不在本次范围

- 出题是否读课件（`evidence` 接线）、难度校验阈值、`max_tokens` —— 都是出题流程，等用户拍板
- 自适应难度（C²）：本次只保证「按套统计正确率」可用，选题策略不写
- 视频产物
- 产物区美化

---

## 9. 待确认

1. 合表后 `source` 之外是否需要保留「按某份试卷仿写」的指向（`exam_file_id`），还是用 title 表达就够
2. 「重练」复制出来的套卡是否共享做题历史口径（我倾向：单独一套，历史各自独立）
3. 删除套卡是否级联删做题历史（我倾向：级联，避免孤儿统计）
