# Q5 第 3 步施工单：判卷异步化 v2

> 2026-11-28。**不新增迁移。** 上游：Q5b 已合并。
> v2 按评审重写：统计口径必须改（两个投影）、互斥要真锁、关停要 drain、前端面板要能换。

---

## 0. 一句话

提交立刻返回，判卷在后台跑，用户先看到「判卷中」，判完面板换掉。

### 0.1 v2 修掉的四条（评审否掉的）

| # | v1 说的 | 实际 |
|---|---|---|
| 1 | 「统计口径一行不改」 | **假的**。`_set_stats` 的 `attempted = sum(1 for latest if latest is not None)` 没有状态判断，去掉过滤后 pending 会把分母顶大、正确率当场掉 |
| 2 | 契约 5（租约）「不适用」 | 豁免结论成立，但**写法错**：滞留 pending 的 regrade CAS 是 no-op，两个并发都拿到 claim |
| 3 | 关停「cancel 就行」 | cancel 之后没有 `await`，任务带着未提交事务活到 `close_db()` 之后 |
| 4 | 「轮询到 done 就渲染」 | **面板不会换**。组件只在 setup 读一次 `latest_attempt`，父页 `:key="question.id"` 不变，attempt 变了组件不重建 |

---

## 1. 详情：两个投影，一个 SQL

### 1.1 为什么要两个投影

去掉 `judge_status='done'` 过滤会让同一题：

```
重答一次 → 新行 pending → 它在 2–10 秒里从"分母"里掉出去（判卷失败则永久掉）
→ 用户看到正确率来回跳
```

而且**卡片与统计要的不是同一行**：

```
卡片：最后一次作答（不管判没判完）—— 要能显示「判卷中」
统计：最后一次**已判**的作答 —— 口径不能因为"正在判"而波动
```

### 1.2 SQL（两个 CTE，一次查询）

```sql
WITH scoped AS (
  SELECT h.* FROM user_quiz_history h
   WHERE h.set_id = :set_id AND h.user_id = :user_id
), ranked_any AS (
  SELECT scoped.*, ROW_NUMBER() OVER (
           PARTITION BY quiz_id ORDER BY created_at DESC, attempt_number DESC) AS rn
    FROM scoped
), ranked_done AS (
  SELECT scoped.*, ROW_NUMBER() OVER (
           PARTITION BY quiz_id ORDER BY created_at DESC, attempt_number DESC) AS rn
    FROM scoped WHERE judge_status = 'done'
)
SELECT a.quiz_id,
       a.judge_status / a.judge_verdict / a.judge_reason / a.is_correct,
       a.correct_answer / a.user_answer / a.created_at / a.attempt_number,   -- 卡片用
       d.is_correct AS done_is_correct, d.attempt_number AS done_attempt      -- 统计用
  FROM ranked_any  a ON ...
  LEFT JOIN ranked_done d ON d.quiz_id = a.quiz_id AND d.rn = 1
 WHERE a.rn = 1
```

**口径只活在这一处**：`_set_stats` 用 `done_*` 那几列，`_quiz_item` 用 `a.*` 那几列。不要再写第二份判断。

### 1.3 连带要改的三处

| 位置 | 现状 | 改成 |
|---|---|---|
| `_set_stats`（`:1391-1393`） | `attempted = sum(1 for latest if latest)`、`correct = sum(latest["is_correct"])` | 用 `done_is_correct is not None` 判分母 |
| `_unjudged_quizzes`（`:1340-1369`） | 与新 `_latest_attempts` 变成同一份数据的两次查询；`:1343-1346` 那段「刻意用两个题目集合」的注释失效 | **删掉这个函数**，从 `latest_done_attempt is None` 数 |
| `_quiz_item` 的 `answered`（`:1217`） | `latest_attempt is not None` → pending 也算「答过」 | 改成 `judge_status == 'done'`（有结论才算答过） |

### 1.4 `unjudged` 要拆成两个

```
judging：judge_status='pending' 且未 stale   → 界面「N 题判卷中」
unjudged：judge_status='failed' 或 stale pending → 界面「N 题未判」
```

**不拆的话，每次提交都会闪一次失败警报**（正常在飞的那 3 秒被当成"未判"）。

统计接口返回：

```json
{"stats": {"total":…, "attempted":…, "correct":…, "accuracy":…,
           "judging": 2, "unjudged": 0}}
```

### 1.5 `stale` 由后端算，前端不算

常数 `JUDGE_STALE_SECONDS = 60` **只在后端一份**。`latest_attempt` 里返回 `stale: bool`。

否则前后端各存一份，一处改了另一处不跟着改。

---

## 2. 提交与后台任务

### 2.1 提交不再等判卷

```python
if needs_judge:
    schedule_judge(history_id=…, …)      # 不 await
# 响应：judge_status='pending'，correct_answer/explanation/judge_reason/judge_verdict 全 None
```

### 2.2 互斥：进程内在途表（不是 CAS）

**v1 的滞留 pending 恢复会破防**：

```
_claim_for_regrade 的 CAS 是
  UPDATE SET judge_status='pending', reason=NULL, verdict=NULL
   WHERE id=:id AND (judge_status='failed' OR judge_verdict='partial')

滞留 pending 的行本来就是 pending、reason/verdict 都是 NULL
→ 这条 UPDATE 是 no-op → 第二个并发请求条件仍成立 → 两个都拿到 claim → 各调一次模型
```

**解法：`judge_scheduler` 用 `history_id` 的在途集合当锁。**

```python
_inflight: set[str] = set()      # history_id

def schedule_judge(*, history_id, ...) -> bool:
    key = str(history_id)
    if key in _inflight:
        return False             # 已在判，别排第二个
    _inflight.add(key)
    ...create_task...
    return True

def _on_done(task, key):
    _inflight.discard(key)
```

`regrade` 在 claim 之前先查 `_inflight`：

```
在途 → 立即 409（不调模型）
不在途 → 先占住 _inflight，再 UPDATE 状态，再调模型
```

**这条只在单进程 uvicorn 下成立**（当前就是，`uvicorn main:app` 无 `--workers`）。**必须写进 docstring**：

```
多进程部署时这份进程内锁失效 → 那时要给 user_quiz_history 加 judge_claim_at 列做 CAS
```

### 2.3 后台执行体必须接住所有异常

`_judge_and_store` 现在只接 `JudgeUnavailable`（`:364`）。一个 `RuntimeError` 会让行**永远停在 pending**，只有 60 秒后用户手点才能捞。

```python
try:
    ...
except JudgeUnavailable:
    → failed
except Exception as exc:                  # noqa: BLE001 —— 代码 bug 不该变成幽灵 pending
    logger.exception("judge_task_crashed", …)
    → failed（同一事务写 judge_status='failed'）
```

### 2.4 八条契约的对应

| 契约 | 怎么满足 |
|---|---|
| 1 统一出口 | `judge_answer` 走 `ChatClient` |
| 2 绝对预算 | 任务自己算 `deadline_at = monotonic() + JUDGE_BUDGET_S`（10s） |
| 3 结果与完成标记同事务 | 事务 2 一条 UPDATE |
| 4 持有条件 | `WHERE id=:id AND judge_status='pending'`，`rowcount=0` 就停 |
| 5 租约心跳 | **具名豁免**：互斥物是在途表（§2.2），不是长任务状态机。**要写进 `AGENTS.md` 第 7 条的例外说明**（见 §3） |
| 6 异常落日志 | `add_done_callback` + `task.exception()` |
| 7 关停写终态 | **具名豁免**，但必须 drain（§3） |
| 8 批量幂等 | 不涉及 |

### 2.5 关停：drain，不是 cancel 就算

```python
# main.py lifespan
async def drain_judge_tasks(timeout: float = 5.0) -> None:
    """把在途判卷任务收干净。关停与测试共用这一个函数。"""
    tasks = list(_pending)
    for t in tasks:
        t.cancel()
    if tasks:
        await asyncio.wait_for(
            asyncio.gather(*tasks, return_exceptions=True), timeout=timeout
        )
```

**必须排在 `close_db()` 之前**（现有顺序是 `worker.shutdown()` → `drain_background_writes()` → `close_db()`，插在中间）。

**不 await 的后果**：任务带着未提交事务活到 `close_db()` 之后，日志里一批「Event loop is closed」。仓库已有 `drain_background_writes` 这个先例。

`drain_judge_tasks` 同时供测试用（验收 #2 不再靠轮询，`await drain()` 就确定）。

---

## 3. `AGENTS.md` 第 7 条加一条例外

契约文件是下一个人判断「这是不是漏了」的唯一依据，只写在被豁免的代码里等于自己给自己发证明。

在第 7 条末尾加：

```
**例外（2026-11-28，Q5 异步判卷）**：一次性短任务（判一道题的模型调用，10s 预算）
不写终态。取消后行停在 `judge_status='pending'`——那是「我们不知道结论」的合法中间态，
且有恢复路径（滞留 `JUDGE_STALE_SECONDS` 后用户可重判）。前提是必须 `await` 到任务退出
（`drain_judge_tasks`），否则会带着未提交事务活到 `close_db()` 之后。
```

---

## 4. 前端

### 4.1 类型先补齐

```ts
// api/quizzes.ts:23 现在只有 'done' | 'failed'
type JudgeStatus = 'pending' | 'done' | 'failed'
```

`judgeStatusOf`（`QuizSetQuestion.vue:76-84`）加 pending 分支——**现在 pending 会落到 `'failed'`**，卡片显示「判卷失败」+「重判」，用户点下去吃 409。

`canRegrade` 也要多一支：pending 且 `stale` 才给。

### 4.2 面板要能换（v1 最大的洞）

```
QuizSetQuestion 只在 setup 读一次 props.question.latest_attempt（:108-126）
父页 :key="question.id"（QuizSetDetail.vue:279）
→ attempt 变了 key 没变 → 组件不重建 → 永久停在「判卷中」
```

**不能简单加 `watch`**——`:118-126` 的注释写明了为什么：跟着 prop 走会让「再答一次」刚回到表单就被上一次的结果顶掉。

**最小改法**：

```
只有当本地 result 是「pending 快照」、且进来的 latest_attempt 已经是 done/failed 时，
同步这一次。其余情况（自己刚提交、点再答一次）一概不动。
```

把这条写成一个 `watch` 加两个守卫，注释里写明为什么不是无条件跟随。

### 4.3 轮询

```
间隔：复用 QUIZ_SET_POLL_INTERVAL_MS（stores/quizSets.ts:22 = 2000），不要写字面量
条件：这套卡里有任意 pending
停止：没有 **未 stale** 的 pending 就停（v1 写「全部不是 pending」，
      被 kill 的行永远是 pending → 每 2 秒打一次接口直到关页面）
上一次没回来不发下一次（pollInFlight）
切套卡 / 卸载清定时器
```

**停止条件只写一处**，与 `syncPolling` 同一纪律。

### 4.4 三态渲染

| `judge_status` | 表现 |
|---|---|
| `pending`（未 stale） | 灰「正在判卷…」+ 置灰提交按钮；不给答案、不给重判 |
| `pending`（stale） | 灰「判卷可能卡住了」+「重判」 |
| `done` | Q5b 的分叉 |
| `failed` | 灰「判卷失败」+「重判」 |

---

## 5. 要改的代码点

| 位置 | 改什么 |
|---|---|
| 新 `services/judge_scheduler.py` | `_inflight`（互斥）+ `_pending`（强引用）+ `schedule_judge` + `drain_judge_tasks` |
| `services/quiz_submission_service.py` | 提交不 await；调 `schedule_judge`；`regrade` 先查 `_inflight`；执行体 `except Exception` 落 failed |
| `services/quiz_set_service.py` | `_latest_attempts` 两投影 SQL；`_set_stats` 用 done 列；删 `_unjudged_quizzes`；`_quiz_item.answered` 改「有结论」；`latest_attempt` 带 `stale` |
| `api/quiz_sets.py` | stats 加 `judging`；regrade 409 文案分「正在判」与「已判完」 |
| `main.py` | lifespan 调 `drain_judge_tasks()`，排在 `close_db()` 之前 |
| `AGENTS.md` | 第 7 条加例外说明 |
| `frontend/api/quizzes.ts` | `JudgeStatus` 加 `pending`；`latest_attempt.stale` |
| `frontend/QuizSetQuestion.vue` | `judgeStatusOf` 加 pending；`canRegrade` 多一支；三态渲染；pending 快照的同步 watch |
| `frontend/QuizSetDetail.vue` | 判卷轮询器（复用间隔常数）；stats 显示 `judging` 与 `unjudged` |

---

## 6. 验收

### 6.1 提交与后台

| # | 用例 | 断言 |
|---|---|---|
| 1 | 提交不等判卷 | 桩卡 5s → 提交 < 200ms 返回，`judge_status='pending'`，三个字段全 `None` |
| 2 | **判完落库（用 drain）** | 提交后 `await drain_judge_tasks()` → 查库 `done`，`is_correct`/`judge_verdict`/`judge_reason` 齐全（不靠轮询，不 flaky） |
| 3 | **强引用的归属** | `_pending` 在完成前含该 task、完成回调后不含；且 `weakref.ref(task)() is task` 在 pending 期间成立。**注释写明：这条证明的是"集合是强引用持有者"，不是 GC 行为**（测试自己持引用，GC 永远收不走，测不出东西） |
| 4 | **非 JudgeUnavailable 异常也落 failed** | 桩抛 `RuntimeError` → 行 `failed`，日志有 `judge_task_crashed` |
| 5 | 持有条件 | 手工把行改成 `done` 后任务回写 → `rowcount=0`，不覆盖结论 |
| 6 | **判卷在事务外（用户可观测量）** | 桩挂起期间 `wait_for(get_detail(...), 0.5)` **成功**且读到 `judge_status='pending'`（不用 `pool.checkedout()`，那是全局池、测试自己的 session 也在里面） |

### 6.2 详情与统计

| # | 用例 | 断言 |
|---|---|---|
| 7 | pending 行可见 | 提交后立刻查详情 → `latest_attempt.judge_status='pending'` |
| 8 | failed 行刷新可达 | 判卷失败后刷新 → `judge_status='failed'` + `stale` |
| 9 | **统计口径不波动** | 一题 done 对、一题 pending → `attempted == 1`、`accuracy == 1.0`（**这是契约，不是测试**——`_set_stats` 必须按 `done` 列算） |
| 10 | **judging 与 unjudged 分开** | 在飞 pending → `judging == 1`、`unjudged == 0`；失败 → `judging == 0`、`unjudged == 1` |
| 11 | `answered` 语义 | pending 行 → `quiz.answered == false`；done 行 → `true` |

### 6.3 互斥

| # | 用例 | 断言 |
|---|---|---|
| 12 | 新鲜 pending 拒绝重判 | `created_at=now()` 的 pending → 409 |
| 13 | 滞留 pending 可重判 | `created_at=now()-120s` → 200，模型 1 次 |
| 14 | **并发重判只调一次** | 两个并发请求打滞留 pending → `chat.calls == 1`，另一个 409（v1 的 CAS 设计下这条必红，所以在途锁是必须的） |
| 15 | 并发提交同一题 | 串行两次 → 两行 pending 各自判；**真并发**会撞 `uq_user_quiz_history_quiz_attempt`（既有 bug，本单只记日志，不当已解决） |

### 6.4 关停

| # | 用例 | 断言 |
|---|---|---|
| 16 | **drain 后无残留** | 判卷在飞时调 `drain_judge_tasks()` → `_pending` 清空、无「Event loop is closed」、无未采集异常 |
| 17 | drain 有上限 | 桩永不返回 → `drain(timeout=0.5)` 在 1s 内返回，不挂死 |

### 6.5 前端

| # | 用例 | 断言 |
|---|---|---|
| 18 | **面板真换** | 组件先渲染 pending 快照，注入 done 的 attempt → 面板从「判卷中」换成结果（组件级测试；`pollTimer === null` 那种断言看不见它） |
| 19 | 停止条件含 stale | 只剩 stale pending → 轮询停（不再发请求） |
| 20 | pending 不显示成失败 | `judgeStatusOf({judge_status:'pending'})` == `'pending'`，不是 `'failed'` |
| 21 | 复用间隔常数 | 轮询间隔取自 `QUIZ_SET_POLL_INTERVAL_MS`，无新字面量 |

### 6.6 不回归 + 真浏览器

| # | 用例 | 断言 |
|---|---|---|
| 22 | 选择题仍同步 | 提交选择题 → 不排后台任务、`judge_status='done'`、模型 0 次 |
| 23 | 三套全量 | `backend: pytest -q` / `pytest -q -m integration` / `frontend: pnpm test && vue-tsc` |
| 24 | **真浏览器用例** | `AGENTS.md` 硬要求：改了用户可见界面就要跑 `frontend/e2e/quiz-history-verify.mjs` 并留截图。本单改了三态展示与轮询，**必须跑** |

---

## 7. 风险

| 风险 | 处置 |
|---|---|
| **进程崩了 pending 没人管** | 滞留 60s 后 `stale=true`，界面给「重判」；轮询因 `stale` 停止，不会无限打接口 |
| **多进程部署时在途锁失效** | docstring 写明：那时要给 `user_quiz_history` 加 `judge_claim_at` 做 CAS |
| 关停不写终态 | `AGENTS.md` 第 7 条具名例外 + `drain` 必须 await |
| 详情带 pending 后统计波动 | 两投影（§1.2），统计只吃 `done` 列；验收 #9 当契约 |
| 每次提交闪"未判"警报 | `judging` / `unjudged` 拆开（§1.4） |
| 真并发提交撞唯一索引 | 既有 bug（`attempt_number` 是 `MAX+1`、两处独立事务）。异步让"手快点两下"更容易踩，本单只加日志，不改结构 |
| 前端轮询打满后端 | 2s（复用常数）+ `pollInFlight` + 有未 stale pending 才轮询 |

---

## 8. 不做

- 不改判卷内容（prompt / verdict 分叉 / 答案可见性）
- 不做 WebSocket / SSE
- 不做判卷队列（行就是任务载体）
- 不修「真并发提交撞唯一索引」（既有 bug，只记日志）
- 不修「详情显示哪一行」的历史语义争议——两个投影已经把它分开
