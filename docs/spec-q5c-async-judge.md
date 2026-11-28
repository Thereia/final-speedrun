# Q5 第 3 步施工单：判卷异步化

> 2026-11-28。**不新增迁移。** 上游：Q5b 已合并（判完才给什么、`judge_verdict` 落库）。
> 这一单只改「什么时候判」，不改判什么、不改给什么。

---

## 0. 一句话

提交立刻返回，判卷在后台跑，用户先看到「判卷中」；判完再把结论推上去。

### 0.1 必须先解决的前置问题

**`pending` 的行在详情里根本看不见。**

```python
# quiz_set_service.py:1306-1308
WHERE h.set_id = :set_id AND h.user_id = :user_id
  AND h.judge_status = 'done'          # ← pending / failed 全被过滤掉
```

后果（不改这条，异步做不成）：

```
提交 → 写 pending → 后台还在判 → 用户刷新详情
→ 这一行被过滤掉 → 界面显示「没答过」
→ 用户以为答案丢了，会重答一次 → 库里两行，一次判卷白做
```

而且这条过滤同时是那条已知债务的根因——**判卷失败那一屏刷新后就不可达**。

**所以本单第一件事：详情只按「每题最后一次尝试」取，不按状态过滤**，由展示层区分三态（`done` / `pending` / `failed`）。统计口径不动（仍只认 `done`）。

### 0.2 改完之后的时序

```
T+0     提交 → 事务1 写行（judge_status='pending', is_correct=NULL）→ 提交 → 200 返回
        响应里 judge_status='pending'，没有答案、没有 verdict
T+0     前端立刻显示「判卷中」（不等任何请求）
T+0     后台任务调模型（事务外，10s 预算）
T+2..10 事务2 回写：is_correct / judge_verdict / judge_reason / judge_status='done'
T+2..10 前端轮询详情 → 看到 done → 渲染评价或答案
```

---

## 1. 后端

### 1.1 提交不再等判卷

```python
# quiz_submission_service.submit_answer
needs_judge = quiz.quiz_type != SINGLE_CHOICE

# 事务 1：写 pending 行并提交（保持现状）
# 事务 1 之后：
if needs_judge:
    schedule_judge(                       # 新增，见 §1.2
        history_id=history_id,
        quiz_id=str(quiz.id),
        question=question_text,
        reference_answer=correct_answer,
        user_answer=user_answer_stripped,
        quiz_type=actual_quiz_type,
    )
    # 不 await
# 响应：judge_status='pending'，correct_answer/explanation/judge_reason/judge_verdict 全 None
```

`_judge_and_store` 改造成后台任务的执行体（逻辑不变：事务外调模型，事务2 回写，`WHERE id=:id AND judge_status='pending'`）。

### 1.2 后台任务的四条契约（AGENTS.md）

新增 `services/judge_scheduler.py`：

```python
_pending: set[asyncio.Task] = set()      # 契约 6 的强引用：asyncio 只持弱引用，
                                          # 仓库在 quiz_generation_worker.py:619-621 栽过

def schedule_judge(**kwargs) -> None:
    task = asyncio.create_task(_run(**kwargs))
    _pending.add(task)
    task.add_done_callback(_on_done)

def _on_done(task: asyncio.Task) -> None:
    _pending.discard(task)
    exc = task.exception()                # 必须取，否则拿不到
    if exc is not None:
        logger.exception("judge_task_failed", error=str(exc))   # 契约 6
```

| 契约 | 怎么满足 |
|---|---|
| 1 外部调用走统一出口 | `judge_answer` 内部已经走 `ChatClient` |
| 2 每次调用有绝对预算 | 任务自己算 `deadline_at = time.monotonic() + JUDGE_BUDGET_S`（10s） |
| 3 结果与完成标记同事务 | 事务 2 一条 UPDATE 写 `is_correct` + `judge_verdict` + `judge_reason` + `judge_status='done'` |
| 4 状态写入带持有条件 | `WHERE id=:id AND judge_status='pending'`，`rowcount=0` 就停手不重试 |
| 5 租约与心跳 | **不适用**（一次性短任务，无长任务状态机）；在 docstring 写明为什么不需要 |
| 6 异常落日志 | `add_done_callback` + `task.exception()` |
| 7 关停时在途任务被取消并写终态 | 见 §1.4 |
| 8 批量改数据要幂等 | 不涉及批量 |

### 1.3 后台任务自己开 session

```python
async def _run(...):
    async with _session_factory() as session:   # 不复用请求的 session
        ...
```

请求的 session 在响应结束时已经关了。

### 1.4 关停：取消，行留 pending

```python
# main.py 的 lifespan 钩子里
for task in list(_pending):
    task.cancel()
```

**取消时不做额外写库**，理由：

```
写 failed 需要一次数据库往返，而关停时库/连接池可能已经在拆
留下的 pending 行不是坏状态 —— 它是"我们不知道结论"，
用户点重判即可（§1.5 已放开滞留 pending）
```

**这条要写进 docstring**，别让下一个人以为"取消时没写终态"是漏了契约 7。契约 7 的前提是"有终态可写"，而这里 pending 本身就是合法中间态、且有恢复路径。

### 1.5 滞留 pending 的恢复：`regrade` 准入

```
现在：judge_status='failed' OR judge_verdict='partial'
加：  judge_status='pending' 且 created_at 早于 now() - PENDING_STALE_SECONDS
```

`PENDING_STALE_SECONDS = 60`（模型预算 10s 的 6 倍，足够容纳排队）。

**不能直接纳入新鲜 pending**——那会让并发重判各调一次模型（Q4 就踩过这个坑）。

`claim-first` 保持：先 `UPDATE ... SET judge_status='pending' WHERE <上面那三个条件>`，`rowcount=0` 立即 409，**拿到 claim 才调模型**。

### 1.6 详情：只按「每题最后一次」取，不按状态过滤

```python
# quiz_set_service._latest_attempts
# 删掉 AND h.judge_status = 'done'
# 保留 DISTINCT ON (quiz_id) ORDER BY quiz_id, created_at DESC, attempt_number DESC
```

返回的 `latest_attempt` 必须带 `judge_status`（Q5b 已加）与 `judge_verdict`、`judge_reason`。

**统计口径一行不改**：`_set_stats` / 正确率 / 知识点掌握度仍只认 `judge_status='done'`。

**顺带修掉的债务**：判卷失败那一屏刷新后可达了（`failed` 行现在能被取到）。

---

## 2. 前端

### 2.1 提交后立刻显示「判卷中」

```
提交响应 judge_status='pending'
→ 不清表单、不发第二个请求，直接渲染「判卷中」
```

### 2.2 轮询详情直到没有 pending

```
QuizSetDetail 增加一个轮询器（照 stores/quizSets.ts:56-84 的写法）：
  条件：这套卡里任一题 latest_attempt.judge_status === 'pending'
  间隔：2s
  停止：全部不是 pending（done / failed）→ 立刻停
  上一轮没回来不发下一轮（pollInFlight）
  切套卡 / 卸载时清定时器
```

**停止条件只写一处**，与现有 `syncPolling` 同一个纪律。

### 2.3 三态渲染

| `judge_status` | 表现 |
|---|---|
| `pending` | 灰色「正在判卷…」+ 转圈；**不给答案、不给重判按钮** |
| `done` | Q5b 的分叉（正确/小错给评价；错误给答案） |
| `failed` | 灰色「判卷失败」+「重判」 |

`pending` 超过 `PENDING_STALE_SECONDS`（前端拿 `created_at` 算）也显示「重判」，否则用户永远卡住。

### 2.4 提交按钮

提交后到判完之前，按钮置灰（防重复提交同一次作答）。判完恢复。

---

## 3. 要改的代码点

| 位置 | 改什么 |
|---|---|
| 新 `services/judge_scheduler.py` | 任务强引用集合、`add_done_callback`、`schedule_judge`、`cancel_all` |
| `services/quiz_submission_service.py` | 提交不再 await 判卷；改调 `schedule_judge`；响应 `pending` |
| `services/quiz_set_service.py` | `_latest_attempts` 去掉 `judge_status='done'` 过滤 |
| `services/quiz_set_service.py` | `regrade` 准入加「滞留 pending」 |
| `api/quiz_sets.py` | regrade 的 409 文案区分「正在判」与「已判完」 |
| `main.py` | lifespan 关停时 `cancel_all()` |
| `frontend/src/components/QuizSetDetail.vue`（或所在容器） | pending 轮询器 |
| `frontend/src/components/QuizSetQuestion.vue` | 三态渲染、pending 置灰按钮、超时显示重判 |
| `frontend/src/api/quiz-sets.ts` | 类型（`judge_status` 已有） |

---

## 4. 验收

### 4.1 提交与后台判卷

| # | 用例 | 断言 |
|---|---|---|
| 1 | **提交不等判卷** | 判卷 stub 卡住 5s → 提交仍在 200ms 内返回，`judge_status='pending'`，`is_correct is None` |
| 2 | **后台判完落库** | 提交后轮询到 `done`，`is_correct` / `judge_verdict` / `judge_reason` 齐全 |
| 3 | **任务被强引用** | `judge_scheduler._pending` 在任务完成前非空；桩里 GC 一次（`gc.collect()`）后任务仍跑完 |
| 4 | **异常落日志** | 判卷抛 `RuntimeError` → 日志里有 `judge_task_failed`，行落 `failed` |
| 5 | **持有条件** | 手工把行改成 `done` 后任务回写 → `rowcount=0`，不覆盖已有结论 |
| 6 | **判卷在事务外** | 判卷桩挂起期间，另一连接能读到 `pending` 行且 `pool.checkedout()==0` |

### 4.2 详情与轮询

| # | 用例 | 断言 |
|---|---|---|
| 7 | **pending 行可见** | 提交后立刻查详情 → `latest_attempt.judge_status='pending'`（改造前查不到这一行） |
| 8 | **failed 行刷新可达** | 判卷失败后刷新详情 → `latest_attempt.judge_status='failed'`，带「重判」 |
| 9 | 统计不含 pending | 一题 done 对、一题 pending → 正确率分母 = 1 |
| 10 | 前端停止条件 | pending 全变 done 后轮询定时器被清（`pollTimer === null`） |
| 11 | 切套卡清定时器 | 轮询中切到另一套 → 旧定时器被清，不发请求 |

### 4.3 滞留恢复

| # | 用例 | 断言 |
|---|---|---|
| 12 | 新鲜 pending 拒绝重判 | `created_at = now()` 的 pending → regrade 409 |
| 13 | 滞留 pending 可重判 | `created_at = now() - 120s` 的 pending → regrade 200，模型被调 1 次 |
| 14 | 并发重判只调一次 | 两个并发请求 → `chat.calls == 1`，另一个 409 |

### 4.4 不回归

| # | 用例 | 断言 |
|---|---|---|
| 15 | 选择题仍同步 | 提交选择题 → 不排后台任务，`judge_status='done'`，模型 0 次 |
| 16 | 三套全量 | `backend: pytest -q` / `pytest -q -m integration` / `frontend: pnpm test && vue-tsc` |

---

## 5. 风险

| 风险 | 处置 |
|---|---|
| **进程崩了 pending 行没人管** | 滞留 60s 后可重判（§1.5）；读侧显示「正在判卷…」并在超时后给「重判」按钮 |
| 关停时不写终态 | 有意：pending 是合法中间态且有恢复路径。docstring 写清（§1.4） |
| 详情带出 pending 后统计口径被误改 | 验收 #9 钉住；`_set_stats` 一行不动 |
| 前端轮询把后端打满 | 2s 间隔 + `pollInFlight` + 有 pending 才轮询 + 全部结束立刻停 |
| 同一题并发提交 | 两行 pending、各自判、各自落库。最后一条按 `attempt_number` 取，结论可能不同——这是"答了两次"的正常语义 |
| 异步后用户立刻关页面 | 后台任务照样跑完（不依赖客户端）。这正是异步的目的 |

---

## 6. 不做

- 不改判卷内容（prompt、verdict 分叉、答案可见性一律不动）
- 不改统计口径
- 不做 WebSocket / SSE 推送（轮询够用）
- 不做判卷队列（不用新表、不用 worker：`user_quiz_history` 的行本身就是任务载体）
- 不做「判卷进度条」
