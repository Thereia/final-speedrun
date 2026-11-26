# 长任务兜底 · 统一方案（v2，已并入对抗评审）

> 状态：**v2 草案**。2026-11-26。依据：`research-long-task-reliability.md`（调研）、`audit-agent-fallbacks.md`（审计）、`review-task-reliability.md`（对抗评审）。
> v2 相对 v1 的实质变化：修掉两处「假装已解决」（计数无条件写、产物行无租约条件）、补一处设计缺口（slot 语义）、心跳与 LLM 解耦、参数改成算式。

---

## 0. 一句话

把散落的兜底收成 **两条不变式 + 四层协议**；业务只写「产物是什么、失败算什么」，租约/重试/幂等/收敛/关停由协议保证。

---

## 1. 两条不变式

### I1：能推导的状态不落列

`generated_count` / `failed_count` / 终态（completed / partial / failed）一律由产物推导：

```sql
generated = (SELECT count(*) FROM quizzes WHERE set_id = :id)
```

**前置条件（v2 新增，必须写进注释）**：题目行**只增不删、不换套**。删套卡是级联删整张，不存在「部分删」。将来若加「删单题 / 移题到另一套」，这条立即失效，必须改成显式维护计数。

### I2：外部调用不在事务里

事务只覆盖数据操作，调 LLM / embedding 期间**不持有连接**。

精确说法（v2 修正）：现状是**连接池耗尽**，不是行锁竞争——`async with self._session()` 从入口一直持有到写库，池里 30 条连接被占满后，连正在流式输出的对话都会在 `pool_timeout` 后 500。

落地：读快照 → 关事务 → 调外部 → 开事务写一行。

---

## 2. 四层协议

### L1 外部调用边界：`call_with_policy`

| 职责 | 规则 |
|---|---|
| 超时 | **绝对 deadline**（整条任务一个预算），不是每层各设时长；每次调用前检查剩余 |
| 错误分类 | 超时 / 429 / 5xx → 重试；4xx → 不重试；分类只写一处 |
| 退避 | 指数 + jitter，带上限 |
| 返回形状校验 | embedding 批次断言 `len(data) == len(batch)`；JSON 解析失败算失败 |
| **同步 SDK 塞进线程** | embedding 是同步调用，必须 `asyncio.to_thread`（v2 新增，v1 漏了） |
| **顺带刷心跳** | 每次重试间隙刷一次心跳（v2 新增，见 L3） |

**不做**：通用重试装饰器（拿不到幂等信息）。

### L2 事务边界：`unit_of_work`

- **产物行与「槽位已完成」同事务**（v2 强化）：写第 N 题与标记第 N 槽完成必须一次提交，否则「题已写、计数未写」这个窗口在**单题之间天然存在**，不用等进程被杀。
- 业务唯一键 + 冲突即成功：`quizzes(set_id, slot)` 唯一、`chunks(file_id, chunk_index)` 唯一。
- **`slot` 的语义是「逻辑位置」，不是插入顺序**（v2 修正）：

  ```
  出题开始时先定计划：slot 0..N-1 → 各分配一个知识点，计划落库
  重试/补缺额时按 slot 补，不按 count 顺延
  ```

  反例（v1 的错）：第 3 题失败、第 4 题成功，按 `count` 顺延去补第 3 题会算出 `slot=4`，撞上已存在的第 4 题。

### L3 长任务编排

**任务行字段**：`status` / `owner`（含认领令牌）/ `lease_expires_at` / `heartbeat_at` / `attempt` / `next_visible_at` / `manual_next_visible_at`

**认领**（一条 SQL，不做先查后改）：

```sql
UPDATE quiz_sets
   SET status='running', owner = :pid || '#' || (attempt + 1),
       lease_expires_at = now() + interval '60 seconds',
       heartbeat_at = now(), attempt = attempt + 1
 WHERE id = (SELECT id FROM quiz_sets
              WHERE status='pending'
                AND COALESCE(manual_next_visible_at, next_visible_at) <= now()
              ORDER BY created_at LIMIT 1
              FOR UPDATE SKIP LOCKED)
RETURNING id, requested_count, attempt
```

**`owner` 必须是「每次认领递增的令牌」**（v2 修正）：`pid` 在 `--reload` 或重启后会复用，区分不了两次认领，起不到 fencing 作用。

**心跳必须与 LLM 调用解耦**（v2 修正，这是审计 #3 的根）：现在是「每道题开始前刷一次，然后 `await` 一次可能长达数分钟的 LLM 调用」——LLM 一阻塞心跳就停，租约到期，活着的任务被判死。改成**每个任务起一个后台心跳协程**（15s 一次，写 `heartbeat_at`），任务结束时取消它；`call_with_policy` 在重试间隙也顺带刷一次。

**参数（按算式，不按形容词）**：

```
lease            = 60s        # 只回答「进程还活着吗」，不背「单步多久」
heartbeat        = 15s        # lease/4，容忍连续 3 次漏刷
step_deadline    = 540s       # 单题绝对预算，与租约解耦
reconcile_period = 30s        # 与 lease 同量级
崩溃恢复时延 ≈ lease + reconcile_period ≈ 90s
```

**关键**：不要把「单题最坏 540s/5400s」设成租约——90 分钟租约等于放弃「30 秒级恢复」。

**常驻收敛**（level-triggered，每轮从数据重算）：

1. `running` 且 `lease_expires_at < now()` → `attempt < 上限` 回 `pending` + 退避；否则 `interrupted`
2. `pending` 且可见时间到 → 派发
3. `running` 但产物已满足终态 → 直接收尾（修「死在收尾前」）
4. `failed` 且 `attempt < 上限` → 置 `pending` + 退避

**所有写计数/写状态的 SQL 必须带条件**（v2 修正，v1 的最大漏洞）：

```sql
-- 反例：现在 update_fields 在 allowed_from 为空时是 WHERE id=:id 无条件写
UPDATE quiz_sets SET ... WHERE id=:id AND status='running' AND lease_expires_at > now()
```

不加这一条，卡被判 `interrupted` 之后旧持有者照样能把计数写进去——「状态撒谎」就是从这里来的。收敛只能事后修复，堵不住写入本身。

**产物行也要带条件**（v2 修正）：`_save_quiz` 现在是裸 `INSERT`，旧持有者恢复后会写进脏题行。改成 `INSERT ... SELECT ... WHERE 该任务仍持有有效租约`，冲突（撞 slot 唯一约束）**视为已完成**，不报错。

**`next_visible_at` 不能挡用户手动操作**（v2 修正）：自动重试的退避用 `next_visible_at`，用户点「补全/重试」用 `manual_next_visible_at`（立即可见），否则退避窗口里用户点了也没反应。

**不用 `LISTEN/NOTIFY` 承载状态**。

### L4 批量维护任务

- 不进服务进程，做成维护脚本
- 幂等键 `(file_id, chunker_version)`，待办集合从「版本落后」重算
- 原子单位 = 一个文件，单事务 `DELETE + INSERT + UPDATE 版本号`
- 入口：`--dry-run` / 单条金丝雀 / 全量
- 与在途任务冲突时拒绝：查**该文件是否被任何 `pending`/`running` 套卡的 `source_file_ids`（JSONB 裸数组，无外键）引用**，不只查 `files` 行

### 横切：优雅关停（v2 修正）

现状有两个洞：

1. `asyncio.create_task` 在 uvicorn 默认配置下**既不被等待也不被取消**
2. `_run_pipeline` 的 `except Exception` **接不住 `CancelledError`**（不继承 Exception），取消时收尾逻辑不跑，卡停在 `running`

落地：

1. 应用维护在途任务集合，shutdown 时**主动 cancel** → `await` 到终态（带短 grace，例如 10s）→ 仍未完成的，把 `lease_expires_at` 置为过去
2. `except BaseException` 或显式捕 `CancelledError`，保证取消路径也写终态
3. `--timeout-graceful-shutdown` 显式设为有限值（默认 `None` = 永不超时）
4. 措辞纠正：单进程关停时**没有「下一轮收敛」**，租约置过期只是让**下次启动的 recover** 立刻接手

---

## 3. 审计 10 条的覆盖（v2 修正版）

| 审计条目 | 由谁解决 | v1 判定 |
|---|---|---|
| #1 出题攥着连接 | **I2** | ✅ 正确 |
| #2 running 只靠启动扫 | **L3 常驻收敛** | ✅ 正确 |
| #3 心跳 vs 租约、计数无条件写 | **L3 心跳解耦 + 条件写**（收敛只是事后修复，不是根治） | ❌ v1 判错 |
| #4 同步 embedding 阻塞 | **L1 的 to_thread**（不是"L1+to_thread"两个并列） | ⚠️ 归类粗糙 |
| #5 题行与计数两个事务 | **L2（slot + 同事务）** | ✅ 正确 |
| #6 Redis 挂时 health 仍 200 | 独立 | ✅ 正确 |
| #7 删号三步非原子 | 独立 | ✅ 正确 |
| #8 并发轮次无串行化 | 独立 | ✅ 正确 |
| #9 上传无体积上限 | **独立的输入资源保护**，与外部调用边界无关 | ❌ v1 判错 |
| #10 后台任务不 drain | **横切关停** | ✅ 正确 |

净结果：**7 条被覆盖，3 条独立**（v1 号称 7 条，实际是 5 条干净 + 2 条勉强）。

---

## 4. 三处取舍的最终结论（含评审裁决）

| 取舍 | v1 主张 | 评审裁决 | v2 结论 |
|---|---|---|---|
| A 不做 fencing token | 同库 + 条件写已等价 | **条件下成立，v1 方案不成立**：条件写只覆盖状态列，产物行是裸 INSERT | 加 `owner`（进程标识，跨认领稳定）+ `lease_token`（每次认领 +1）；产物行条件写；撞 slot 唯一约束**视为已完成**。不引入独立 fencing 服务。**真正的多进程 fencing 记成「开多进程前必做」**——单进程下它不是防旧持有者的，是防重复排期的 |
| B 放弃 `generated_count` 列 | 全推导 | **成立，但列表页要一条 `GROUP BY`**，不逐套 `count(*)`（已有 `ix_quizzes_set` 索引） | 采纳；物化视图/缓存列是对账过度设计 |
| C 自研 reconciler | 不引入引擎 | **成立**；反转条件四个：跨服务补偿 / 跨天等待 / 需要可重放 / 跨服务异步回传 | 采纳；**视频渲染本身不触发反转**，它要的是第二个 worker 进程（CPU 密集） |

---

## 5. 分阶段落地

| 阶段 | 内容 | 验收（都要在杀进程条件下复现） |
|---|---|---|
| R1 | I2（外部调用出事务）+ L1（绝对 deadline、错误分类、形状校验、to_thread） | 点 50 道题，对话仍能正常流式输出；embedding 短返时任务失败而不是静默丢块 |
| R2 | 任务行字段（含 `lease_token`）+ 认领 SQL + **排期前判「是否已在跑」** + 常驻收敛 + 全局心跳循环 + 条件写 | `kill -9` 后 **90 秒内**卡片自动恢复可重试；同一张卡连点两次只跑一次 |
| R3 | `quizzes.slot`（逻辑位置，补缺额取第 i 个空槽）+ `UNIQUE(set_id, slot)` + 计数改推导 + 产物行条件写（撞约束视为已完成） | 同一次重跑**不会多出题**；重复排期时第二份静默收敛而不是报错 |
| R4 | 优雅关停：在途集合 + 主动 cancel + `CancelledError` 收尾 + grace 超时 | `Ctrl+C` 时卡片不会停在 running |
| R5 | 维护任务模板（重切按它写） | 半途杀掉，重跑结果与一次跑完一致 |

---

## 6. 明确不做

- 通用重试装饰器 / 通用降级框架
- 独立 fencing 发号服务、自研分布式锁
- `LISTEN/NOTIFY` 承载状态
- Temporal / Restate / Celery / RQ（反转条件见 §4-C）
- 用「重启再跑一遍」代替幂等（LLM 调用有成本）
- 把最坏单步耗时设成租约

---

## 7. 三个细节的最终决策（第二轮评审后定）

| 问题 | 决定 | 理由 |
|---|---|---|
| 出题计划落哪 | **方案乙**：`quizzes` 只加 `slot`，不建 `quiz_slots` 表 | 建 `quiz_slots(status)` 等于把「槽位有没有被填」再存一份，而它由 `quizzes(set_id, slot)` 唯一决定——这正是 I1 要禁止的重复真相。计划本身（一题一点、同点最多 2 题）已由 `quiz_set_knowledge_points` 编码，缺的只是「第 i 题填哪个 slot」这个派生关系 |
| 心跳协程粒度 | **全局一个循环批量刷**，`WHERE owner = :me`（精确等值） | 每任务一个定时器会把「心跳与任务生命周期」重新耦合回去。`owner` 存**进程标识**（跨认领稳定，用于精确匹配）；`lease_token` 另开一列，**每次认领 +1，只用于条件写**，不用于心跳定位。用 `owner LIKE` 会在 `--reload`/pid 复用时串到已死进程的租约上 |
| 关停 grace | **10s + 主动 cancel** | 收敛 90s 内能恢复，等 60s 的唯一收益是省一次 LLM 调用；而单题最坏 5400s，grace 给多长都「刚好不够」。前提是 `CancelledError` 要接住 |
| 产物行条件写 + 撞约束视为已完成 | **R3 里做，但价值不是 fencing** | 单进程协程模型下「旧持有者冻结后恢复」是伪场景。它真正的价值是**幂等收敛**：`schedule_generation` 每次排期都 `create_task`，同一张卡在**一个进程里就能被排期两次**（接口排期 + 轮询器同时抢、或用户连点），撞 `UNIQUE(set_id, slot)` 时静默收敛成已完成，而不是抛 `IntegrityError`。真正的多进程 fencing 记成「开多进程前必做」 |

**评审额外发现（本轮新增，不属于 L1–L4）**：同一张卡可以被重复排期——`worker` 里排期处每次调用都 `create_task`，没有「是否已在跑」的判断。这属于认领前的一道闸，建议在 R2 一起加（认领 SQL 的条件 UPDATE 只能挡住第二次认领，挡不住第二次已开始的 `_run_pipeline` 读到旧快照）。
