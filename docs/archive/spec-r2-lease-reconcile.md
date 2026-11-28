# R2 施工单 v3：认领 + 租约 + 常驻收敛 + 心跳解耦

> 状态：**待评审**（v3）。2026-11-26。上游方案 `docs/archive/plan-task-reliability.md`（§2 L3、§7 三个细节）；缺陷来源 `docs/audit-agent-fallbacks.md`（#1 #2 #3 #10）；对抗评审 `docs/archive/review-task-reliability.md`（§1-L3、§2-A、第四处、第五处、第六处）。
> v2 并入第一轮评审的 16 条意见（5 条必须改 / 3 条可简化 / 3 个单进程泄漏点 / 3 个语义问题 / 3 条确认）。v3 追加第二轮增量评审的 3 条（F1–F3）。处置见 §0。
> 前序：`docs/archive/spec-r1-outside-transaction.md` 已完成（提交 `590501d`…`9ffd428`）。R1 的成果是**外部调用出事务 + 统一调用边界**，R2 直接接在它后面，不重做 R1 的任何一件。
> 本单只做 R2。不碰 `quizzes.slot`（R3）、不碰完整优雅关停（R4）、不碰维护脚本（R5）。

---

## 0. 评审意见处置表（v3）

未采纳的只有 C1 一条的半边，理由在行内。其余全部采纳，改动位置写在「落在哪」。F 组是第二轮的增量意见。

| # | 评审意见 | 处置 | 落在哪 / 理由 |
|---|---|---|---|
| A1 | `_forget` 必须同时 `_leases.pop`，否则每次正常收尾都误报 `lease_lost` | **采纳，并加一层** | §5.6。只 pop 还不够：心跳与收尾之间有竞态，差集必须回库确认状态才能分清「正常收尾」与「真被抢」（§4.5） |
| A2 | `shutdown` 只 cancel `_tasks`，漏了 `_background_jobs` | **采纳** | §8.1。根因是两套集合，合成一套 `_jobs`（全部管线任务，强引用）+ `_leased`（租约账），关停只认一个集合 |
| A3 | §5.2 收尾 SQL 漏 `IS NOT NULL`，NULL-running 卡永远进不了候选 | **采纳「NULL 当已过期」那一支** | §2.5、§5.2、§5.3。用 `COALESCE(lease_expires_at, '-infinity') < now()`，顺带删掉回填，迁移回到 100% 纯加法 |
| A4 | `fill_failures` 归零 `lease_reclaims` 没有落地点 | **采纳** | 新增 §6.6，给出 SQL 与调用位置（`quiz_set_service:393-405`） |
| A5 | 「`now()` 必须是 DB 时钟」没写成硬约束 | **采纳** | 新增 §1.4 不变式 + 5 处现状违例（按硬/软分类）+ c5 的 grep 验收 |
| B1 | §9.3「连点两次只跑一次」是伪验收（改前就绿） | **部分采纳** | 删掉独立小节，作为**回归锁**并进 `test_claim_is_single_winner` 的第二条断言（§9.4）。它证明不了本次改动，但不锁住会回退 |
| B2 | §4.4 / §4.6 反证压成各一段 | **采纳** | §4.4、§4.6 各留「决定 + 代价」 |
| B3 | 「受守卫」这个术语没定义 | **采纳** | §5.4 只定义一次并列出三条判据；行文改用「三条写入 SQL」；`domain.py` 加一行注释（c1 交付） |
| C1 | 回收 SQL 不带 `owner`，多进程会回收别人刚认领的行 | **部分采纳：不改 SQL** | §10.3。回收的判据是「这笔租约没人续了」，不是「不是我的」。带 `owner` 会让「别的进程死了、它的卡也没人收」变成永久卡死。真实风险是「A 被暂停 > lease 时 B 接手」，那是租约协议的定义行为，用 §10.3 的风险行写明 |
| C2 | app 时钟 vs DB 时钟 | **采纳（与 A5 同一处）** | §1.4 不变式 + §10.3 风险行 |
| C3 | 单卡挂住 → 全局停摆（cap=1 时 `running_count` 恒 1） | **采纳** | §10.3 风险行 + §5.6 的 `quiz_worker_cap_starved` 日志；取舍指向 §12 第 5 条 |
| D1 | 钱算谁的：`LeaseLost` 停手时已花的 LLM 调用不记账 | **采纳，写成不变量** | §6.3。不记账是对的（写了就是替别人撒谎），补一条沉没成本日志让浪费可观测 |
| D2 | 两套 fencing 判据的分工要写清 | **采纳** | §6.1 新增分工表：`lease_token` 守卫「持有者自己的写」，`lease_expires_at` 守卫「收敛对无人续租的行动手」 |
| D3 | `count(*)` 判据在 R3 之前过宽（6 行 ≥ requested 5 也判 completed） | **采纳，写成接受的过渡态** | §5.2 第四条 |
| E1 | 心跳加 `AND id = ANY(:set_ids)` | **保留（评审已同意）** | §4.6 |
| E2 | `lease_reclaims` 命名，注释要写死「不数用户重试」 | **采纳** | §2.3 给出注释原文，c1 落到 `models.py` 的列注释 |
| E3 | 上限 3 次的理由要改：不是怕烧额度 | **采纳，已改写** | §5.3。真正的代价是崩溃循环把整个进程反复带走，以及其他卡一直看不到终态（回收本身不烧钱） |
| F1 | `_jobs` 的 done 回调丢了 `quiz_set_generation_crashed` 异常日志 | **采纳** | §5.6 新增 `_track(task, set_id)`，回调做两件事：摘引用 + 异常落日志，文案沿用现状不改名 |
| F2 | I3 的 5 处违例要按硬/软分类 | **采纳** | §1.4 的表格加「类别」列；硬 3 处由 c2/c5 的替换或删除消灭，软 2 处 c4 顺手改；验收见 c4/c5 行 |
| F3 | `quiz_worker_cap_starved` 要写处置指引 | **采纳** | §5.6 与 §10.3 各加一句：看到这条 warning 就是该决定「提 cap」还是「加单题 deadline」的时候 |

---

## 0.1 一句话

把「崩溃后卡片能不能自己活过来」从**只靠启动扫一次 + 十分钟租约**，换成**判据在库里的租约 + 15 秒一次的心跳 + 30 秒一轮的收敛**，并让所有状态/计数写入都带上「我还持有租约」这一个条件。

---

## 1. R2 解决什么，不解决什么

### 1.1 解决的四个缺陷（审计编号）

| # | 现状 | R2 的处置 |
|---|---|---|
| #2 | `running` 只靠 `start()` 里扫一次（`worker:396`），崩溃后 10 分钟内重启就永远捞不回来 | 收敛进常驻循环，每 30 秒一轮，判据是 `lease_expires_at` |
| #3 | 心跳与 LLM 调用是同一个协程串行（`worker:219-222` 之后 `await generate...`），单题最长 5400s ≫ 600s 租约；随后 `update_fields` 无条件写（`quiz_set_service:157`），`finish()` 返回值被丢（`worker:273`） | 心跳移进独立全局循环；持有者的每次写入带 `lease_token` 条件（§6.1.1 的分工）；`finish` 返回值必须检查 |
| #1 | （R1 已修）LLM 期间攥着连接 | 不重做。R2 只保证「不把 R1 的短事务又拉长」 |
| #10 | 后台任务不随关停 drain | R2 只做最小一段：关停时把租约显式置过期。drain 与 `CancelledError` 收尾留给 R4 |

### 1.2 明确不做

- `quizzes.slot`、`UNIQUE(set_id, slot)`、计数改推导、**产物行条件写**（R3，方案 §7 已裁决）
- 完整优雅关停：`except BaseException`、主动 cancel、`drain` 在途任务（R4）
- 多进程 fencing 服务。方案 §4-A 的原话不变：单进程下 `owner + lease_token` 不是防旧持有者，是防重复排期与观测。真正的多进程 fencing 记在「开多进程前必做」
- 进度看门狗（「N 分钟没产物就判死」）。理由在 §4.4

### 1.3 R1 已就位、本单直接依赖的部分

| 依赖 | 位置 | 为什么 R2 敢依赖它 |
|---|---|---|
| `_save_quiz` 自己开短事务 | `quiz_generation_service:1433-1465` | R2 的管线仍然逐题落库，不再持有跨题事务 |
| GLM 校验走 `call_with_policy` + `to_thread` | `quiz_generation_service:1345-1354` | 单步有预算上限，心跳不用为「一步多久」负责 |
| embedding 走统一边界 | `parsers/embedding.py:55`、`:79` | 同上 |
| 调用边界有绝对 deadline | `llm/policy.py:91-156` | 退避不会越过预算 |

**一处 R1 没覆盖、R2 必须记下来的事实**：出题的 LLM 调用（`quiz_generation_service:645-693 _ask_json`，走 `ChatClient`）**没有绝对 deadline**，只有 `CHAT_TIMEOUT = httpx.Timeout(300.0, connect=8.0)`（`llm/chat.py:40`）与 `max_retries=2`（`llm/chat.py:69`）。所以单步的硬上界是 `3 外层 × 2 次 _ask_json × 3 次 HTTP × 300s = 5400s`（推算，与审计 §2.2 一致）。心跳解耦后这条上界仍然成立，**它是有界的，不是无限**。方案 §2 写的 `step_deadline = 540s` 没有在 R1 落地，是否在 R2 补，见 §12 待评审第 3 条。

### 1.4 不变式 I3：租约上的时间只有一个时钟，而且必须是 DB 的

R2 引入的所有时间判据与所有时间写入，一律用 SQL 的 `now()`。**禁止在 Python 里 `datetime.now()` 算好再传进 SQL。**

理由不是洁癖。`now()` 走的是数据库服务器时钟，`datetime.now(timezone.utc)` 走的是应用进程时钟。两套钟的偏差在大多少机器上是毫秒，但在 NTP 回拨、容器时钟漂移、手工改时区的机器上可以是秒到分钟级。偏差一旦超过 `lease`：

- app 钟比 DB 快 61 秒 → 刚认领的卡下一次收敛就被判超租约，重跑一张正在跑的卡；
- app 钟比 DB 慢 → 死了的卡永远等不到过期，回到「永久 running」。

两种都**静默**。不会有异常，只有一堆看起来合理的日志。

现状违例（R2 必须一起改）。按「是否参与租约判据」分两类，处置不同：

| 位置 | 现状 | 类别 | 处置 |
|---|---|---|---|
| `worker:156` | 认领时 `now = datetime.now(timezone.utc)`，写进 `started_at` / `heartbeat_at` | **硬** | 与租约三列同源。c2 的认领 SQL 整体替换它，时间在 SQL 里算 |
| `worker:362` | `recover_stale_sets` 的 `now`（判超租约的参考时刻） | **硬** | 参与租约判据。随 §10.2 的方法删除一起消失，不是改写 |
| `quiz_set_service:218` | `stale_running_ids` 的 `cutoff = datetime.now(utc) - timedelta(...)` | **硬** | 同上，随 §10.2 删除 |
| `worker:341` | `_fail_quietly` 的 `completed_at` | **软** | 只给前端展示，不参与任何租约判据。改成 SQL `now()` 更干净（口径统一），不改也不会坏 |
| `quiz_set_service:243` | `finish` 的 `completed_at` | **软** | 同上 |

落地规则：这三类写入（租约三列、`next_visible_at` / `manual_next_visible_at`、`completed_at` / `started_at`）在 SQL 里写 `now()`；Python 侧的时间只用于日志文本。只读的可见性判据（`claimable` 那条 WHERE）也一并放进 SQL，不用 Python 算 cutoff。

两类违例的验收不同，别混：

- **硬 3 处**：c2 消灭 `worker:156`（认领 SQL 换掉整个 `_claim`），c5 消灭 `worker:362` 与 `quiz_set_service:218`（方法删除）。**c5 结束时 `datetime.now` 在这两个文件里必须 grep 零命中**（日志语句除外）。
- **软 2 处**：c4 顺手改（改的就是这两个函数），但**验收只要求「不再新增」**，不要求零命中。理由：它们不参与判据，因为一个展示用时间戳卡住提交不值。

落地时的一个实现细节：需要写 `now()` 的地方有两个来源。

- 专用 SQL（`claim` / `claim_next` / `reclaim_expired` / `renew_leases` / `expire_leases` / `mark_manual_retry`）直接写 `now()`，不经过参数绑定。
- `_write` 的字段映射（`finish` / `_fail_quietly` 传 `completed_at`）。这里加一个哨兵常量 `SQL_NOW`，`_write` 见到它就拼 `now()` 而不是 `:completed_at`。**不要用字符串 `'now()'` 冒充值**：那会被当成时间字面量，PostgreSQL 直接报错或写进一个诡异的时刻。

可机械检查（c5 的验收）：

```powershell
Select-String -Path backend\workers\quiz_generation_worker.py,backend\services\quiz_set_service.py -Pattern 'datetime\.now'
# 期望：零命中，或只命中日志语句
```

这一条不是 R2 发明的。`worker:362` 与 `quiz_set_service:218` 现在就在用 app 钟算 cutoff，只是原来的租约是 600s，偏差被淹没；换成 60s 之后同一个偏差就是致命的。**租约越短，对时钟一致性的要求越硬**，这条要写进 `LEASE_SECONDS` 常量的注释里。

---

## 2. 数据模型（迁移 `019_quiz_set_lease.py`）

### 2.1 编号

`backend/migrations/` 现有 `016_quiz_sets.py`、`018_quiz_materials.py`。`017` 是 `016` 注释里预留的「删旧表」号，从未落地（`storage/models.py:327-328`、migrations/README 均如此记载）。所以 018 之后的下一个空号是 **019**，不是 017。

### 2.2 六个新列

| 列 | 类型 | 默认 | 谁写 | 语义 |
|---|---|---|---|---|
| `owner` | `varchar(80)` | NULL | `claim` / `claim_next` 写，`reclaim_expired` 清 | 进程身份，跨认领稳定。格式 `主机名:pid:8位随机`，例 `devbox:41822:9f3c1ab2` |
| `lease_token` | `bigint NOT NULL DEFAULT 0` | 0 | `claim` / `claim_next` 里 `+1` | 认领代数。只用于条件写（fencing），不用于定位、不用于统计 |
| `lease_expires_at` | `timestamptz` | NULL | `claim` / `renew_leases` 写，`reclaim_expired` 与收尾清 | 租约到期时刻。**唯一参与过期判定的列**。NULL 一律按「已过期」处理（§2.5） |
| `lease_reclaims` | `integer NOT NULL DEFAULT 0` | 0 | `reclaim_expired` 里 `+1`，`fill_failures` 归零 | 被超租约回收过几次。防崩溃循环把进程反复带走（不是防烧额度，§5.3） |
| `next_visible_at` | `timestamptz` | NULL | `reclaim_expired` 写 | 自动退避的可见时刻 |
| `manual_next_visible_at` | `timestamptz` | NULL | `fill_failures` 写，`claim` / `claim_next` 清 | 用户手动触发的可见时刻，优先级高于 `next_visible_at` |

`heartbeat_at`（`storage/models.py:381`）**保留**，语义收紧为「最后一次心跳的观测值」。R2 之后它**不参与任何 WHERE**，判据只认 `lease_expires_at`。

### 2.3 为什么没有 `attempt` 列（D1）

方案 §2 的字段清单写的是 `attempt`，评审 §1-L3 提醒 `attempt` 不能和 `auto_retries_used` 混。R2 的裁决：**不加 `attempt`**，改叫 `lease_reclaims`。

- 它要数的事只有一件：这张卡被「超租约回收」了几次（崩溃循环）。
- `lease_token` 数的是「认领了几次」；`auto_retries_used`（现有列，`models.py:371`）数的是「自动重试策略用掉几次」（`worker:158-160` 在 `failed → running` 时 +1）。
- 三个数长得像，含义完全不同。叫 `attempt` 必然被后人当成其中另一个。给一个自解释的名字，比写三段注释便宜。

`lease_reclaims` 的列注释与 `models.py` 里的注释必须写死这一句，不能只写在施工单里：

```python
# lease_reclaims 只数「超租约回收」，不数用户重试；用户重试看 auto_retries_used。
# 它回答的是「这张卡把 worker 跑死过几次」，达到上限就交给用户手动重试。
lease_reclaims = Column(Integer, nullable=False, default=0, server_default=text("0"))
```

六个新列各有一个写入方，写进表 2.2 最后一列。**没有一列有两个写入方**，这是 R2 要守住的口径。

### 2.4 迁移写法（照 018）

`backend/migrations/019_quiz_set_lease.py` 的结构直接抄 `018_quiz_materials.py`：`CREATE_STATEMENTS` / `ALTER_STATEMENTS` / `INDEX_STATEMENTS` 三个元组 + `_add_column()` 的「先查 information_schema 再加」+ `@dataclass MigrationReport` + `apply(session_factory=get_session)`。

```sql
ALTER TABLE quiz_sets ADD COLUMN IF NOT EXISTS owner varchar(80);
ALTER TABLE quiz_sets ADD COLUMN IF NOT EXISTS lease_token bigint NOT NULL DEFAULT 0;
ALTER TABLE quiz_sets ADD COLUMN IF NOT EXISTS lease_expires_at timestamptz;
ALTER TABLE quiz_sets ADD COLUMN IF NOT EXISTS lease_reclaims integer NOT NULL DEFAULT 0;
ALTER TABLE quiz_sets ADD COLUMN IF NOT EXISTS next_visible_at timestamptz;
ALTER TABLE quiz_sets ADD COLUMN IF NOT EXISTS manual_next_visible_at timestamptz;
```

全部 `ADD COLUMN IF NOT EXISTS`，不删列、不改类型、不建表，重复执行是 no-op。

### 2.5 不回填，NULL 一律当「已过期」

019 是 **100% 纯加法**：六个 `ADD COLUMN IF NOT EXISTS`，不 UPDATE 一行、不删列、不改类型。

老数据里 `status='running'` 但 `lease_expires_at IS NULL` 的行怎么处理：**读侧把 NULL 当过去**，判据统一写成

```sql
COALESCE(lease_expires_at, '-infinity'::timestamptz) < now()
```

为什么是「当过期」而不是「当有效」：

- 这两条路上都不存在「活着但没租约」的持有者。R2 的每条认领路径都会写非 NULL 的 `lease_expires_at`（§3.1 两条 SQL 里写死的），所以 NULL 只可能来自「升级前就在跑、升级时被重启掉」的行，以及手工改过的数据。前者没有持有者，后者不该被保护。
- 「当有效」等于给这些行一张无限长的租约，那正是 R2 要杀的永久卡死，换了个形状回来。
- 而不判 NULL 更糟：`NULL < now()` 求值是 NULL 而不是 true，这些行**既不会被收尾也不会被回收**，一个字节都不会动。

这一条与 §3.2 的 `'-infinity'` 是同一套口径：**R2 里所有时间列，NULL 都解释为「无限久以前」**，三处（`next_visible_at`、`manual_next_visible_at`、`lease_expires_at`）写法一致，不用记三个特例。

代价要写清：升级瞬间，所有「升级前在跑的 running 行」会立刻进入 §5 的候选集，按 §5.1 的顺序先收尾（题已够数）再回收（不够数）。这不烧额度，因为 R1 的 `_save_quiz` 查重（`:1437-1455`）会挡住重复题；真正多花的是一次资料准备（`prepare_quiz_sources`）。

**部署顺序约束（写进迁移文件头）**：先跑 019，再起新代码。反过来会怎样：`models.py` 里有列、库里没有，任何 `SELECT` `QuizSet` 的语句都会 `UndefinedColumn`，出题接口和 worker 一起挂。`create_all` 只补表不补列（migrations/README「两种库」一节写的就是这件事）。

### 2.6 索引（D2）

R2 **不建新索引**，复用 `ix_quiz_sets_status`（`models.py:386`）。

理由：`quiz_sets` 的行数是「几十套到几千套」量级，一轮收敛是 3 条全表顺序扫（几千行 ≈ 亚毫秒）。多一个索引就是要多维护一个索引，而且 `reclaim_expired` 与 `finish_satisfied` 的 WHERE 一旦改，索引就静默失效。

什么时候该建：单进程 `reconcile_once()` 的耗时（打日志）超过 100ms，或 `quiz_sets` 超过 10 万行。那时加的是部分索引 `CREATE INDEX ... ON quiz_sets(lease_expires_at) WHERE status = 'running'`。

---

## 3. 认领（claim）

### 3.1 两条 SQL

**A. `claim_next()`，挑一行**（收敛循环派发用）

```sql
UPDATE quiz_sets AS q
   SET status = 'running',
       owner = :owner,
       lease_token = q.lease_token + 1,
       lease_expires_at = now() + make_interval(secs => :lease_seconds),
       heartbeat_at = now(),
       started_at = COALESCE(q.started_at, now()),
       error_message = NULL,
       manual_next_visible_at = NULL,
       auto_retries_used = CASE WHEN q.status = 'failed'
                                THEN q.auto_retries_used + 1
                                ELSE q.auto_retries_used END
  FROM (
        SELECT id FROM quiz_sets
         WHERE status = ANY(:claimable)                                  -- pending/failed/partial/interrupted
           AND COALESCE(manual_next_visible_at, next_visible_at, '-infinity'::timestamptz) <= now()
           AND (status <> 'failed' OR auto_retries_used < :auto_retry_limit)
         ORDER BY created_at
         LIMIT 1
           FOR UPDATE SKIP LOCKED
       ) AS c
 WHERE q.id = c.id
RETURNING q.id, q.lease_token, q.requested_count, q.generated_count;
```

**B. `claim(set_id)`，指定一行**（接口排期后 worker 拿到 id 用）

与 A 同形，去掉 `FROM` 子查询与 `SKIP LOCKED`，把 `q.id = c.id` 换成完整条件：

```sql
UPDATE quiz_sets
   SET status = 'running',
       owner = :owner,
       lease_token = lease_token + 1,
       lease_expires_at = now() + make_interval(secs => :lease_seconds),
       heartbeat_at = now(),
       started_at = COALESCE(started_at, now()),
       error_message = NULL,
       manual_next_visible_at = NULL,
       auto_retries_used = CASE WHEN status = 'failed' THEN auto_retries_used + 1 ELSE auto_retries_used END
 WHERE id = :set_id
   AND status = ANY(:claimable)
   AND COALESCE(manual_next_visible_at, next_visible_at, '-infinity'::timestamptz) <= now()
   AND (status <> 'failed' OR auto_retries_used < :auto_retry_limit)
RETURNING id, lease_token, requested_count, generated_count;
```

B 不需要 `SKIP LOCKED`。单行并发由行锁加 READ COMMITTED 的条件重检兜住：输的那一方拿到行锁后重算 WHERE，`status` 已经不是 `claimable`，影响 0 行。`SKIP LOCKED` 只在「从一堆候选里挑一行」时才有意义。

### 3.2 `'-infinity'` 那一段不是装饰

`next_visible_at` 对老数据是 NULL。`COALESCE(manual, next)` 的结果仍是 NULL，而 `NULL <= now()` 求值是 NULL，不是 true，于是**整张卡永远不可认领**。`COALESCE(..., '-infinity')` 让 NULL 等价于「一直可见」。

这是 §2.5 那条统一口径的一个实例，不是特例：**三个时间列（`next_visible_at`、`manual_next_visible_at`、`lease_expires_at`）的 NULL 都解释为「无限久以前」**。纯加法迁移留下 NULL，读侧必须把 NULL 解释对，否则漏一行就是永久卡死。

### 3.3 为什么不能「先查后改」（D3）

现状 `_claim`（`worker:150-173`）已经是「先 `_snapshot` 读一行（152），再 `transition` 条件 UPDATE（162）」。它的**状态那一半是安全的**：`transition` 的 `WHERE status = ANY(:allowed_from)` 是一条语句里的判定，两个调用方只有一个赢。

R2 要加的是 `lease_token`。一旦令牌由 Python 从快照算（`token = snapshot["lease_token"] + 1`），就变成经典的丢失更新：

```
T1 读到 lease_token=3  →  打算写 4
T2 读到 lease_token=3  →  打算写 4
两人都写 4  →  两次认领共用一个令牌  →  两个管线都认为「我是这一次」
```

条件写的基础没了，后面 §5 的所有守卫一起失效。所以令牌只能是 SQL 里的 `lease_token + 1`，并且必须和「挑哪一行」「改状态」在同一条语句里。这是「一条 SQL」的全部理由，不是为了少一次往返。

### 3.4 认领失败（影响 0 行）时调用方做什么

| 调用方 | 0 行时 |
|---|---|
| `process_quiz_set` | 记 `quiz_set_not_claimable`（info，与 `worker:127` 同一句），直接返回。不重试、不抛 |
| 收敛派发循环 | 退出本轮派发（候选已经没有了），等下一个 tick |
| 自动重试（`worker:139`） | 直接返回 |

**不抛异常**的理由：0 行是「别人先动手了」这个正常结果，不是错误。抛异常会被 `schedule()` 的 done 回调（§5.6）当成崩溃，打一条 `quiz_set_generation_crashed`，把重复点击变成 ERROR 日志，掩盖真的崩溃。

---

## 4. 心跳

### 4.1 形态：一个全局循环，一条批量 UPDATE

```python
# workers/quiz_generation_worker.py，与收敛循环并列的第二个协程
async def _heartbeat_loop(self) -> None:
    while self.running:
        await asyncio.sleep(self.heartbeat_seconds)      # lease/4
        if not self._leased:                             # 在途集合为空就不发 SQL
            continue
        try:
            await self._heartbeat_once()                 # 实现见 §4.5
        except Exception as exc:
            logger.error("quiz_worker_heartbeat_error", error=str(exc))
            continue                                     # 心跳循环不能因为一次 DB 抖动退出
```

```sql
UPDATE quiz_sets
   SET heartbeat_at = now(),
       lease_expires_at = now() + make_interval(secs => :lease_seconds)
 WHERE status = 'running'
   AND owner = :owner
   AND id = ANY(:set_ids)
RETURNING id;
```

`owner` 用**等值**比较，不是 `LIKE`。理由写在方案 §7：`--reload` 与 pid 复用会让 `LIKE 'host:1234%'` 串到已经死掉的进程的租约上，把别人的卡续活。等值比较下，`owner` 里那 8 位随机串保证「重启后的同一个 pid」也匹配不上。

### 4.2 参数算式（D4）

只配一个旋钮 `quiz_worker_lease_seconds`，其余全部推导：

```
lease            = 60s           # 配置项
heartbeat        = lease / 4     = 15s
reconcile        = lease / 2     = 30s
reclaim_backoff  = lease * n / 2 # n = lease_reclaims，即 30s / 60s / 90s
恢复上界          = lease + reconcile = 90s
```

为什么只配一个数：三个数各配一次，改租约时忘了改心跳，结果是「租约 60s、心跳 60s」，第一次漏刷就整批误判。推导出来的数不会漂。

为什么心跳是 lease/4 而不是 lease/2：`lease/heartbeat = 4`，连续漏刷 3 次才过期。漏刷的现实来源是 DB 连接池等待（`database_pool_size=20`、`database_max_overflow=10`，`storage/database.py:19-20` 没传 `pool_timeout`，取 SQLAlchemy 默认 30s），一次 30s 的抖动在 lease/4 下有 3 次机会，在 lease/2 下只有 1 次。

为什么不是 lease = 单步最长（5400s）：恢复要等 90 分钟，用户早就去点「补全」了，而「补全」被 `running` 挡住（`quiz_set_service:402-403`），等于没有出路。方案 §2 那句「不要把最坏单步设成租约」讲的就是这个。

为什么不是 lease = 30s：只留 1 次漏刷机会，一次池等待就整批误判。误判的代价是重跑一张卡（真额度），比多等 30s 贵得多。

恢复上界 90s 是**上界**不是均值：进程死时租约还剩 0…60s，收敛最迟 30s 后看到过期，所以实测大概率在 60s 上下，最坏 90s。

### 4.3 与 LLM 调用解耦：具体是删掉什么

R2 删掉 `worker:219-222` 那段「每题开始前刷一次心跳」，以及 `worker:241-246`、`worker:261-265` 里的 `heartbeat_at` 字段。管线里一个心跳都不写。

解耦后的语义变化要写进代码注释：**心跳回答的是「这个进程还活着」，不是「这一步在推进」**。一张卡在服务端连不上模型、`to_thread` 里等了 25 秒，心跳照刷，租约不过期，卡不会被误判。代价是「真的挂住」的卡要等上界（5400s，见 §1.3）自然结束，R2 不额外装看门狗（§4.4）。

### 4.4 为什么不在 `call_with_policy` 的重试间隙刷心跳

决定：不刷。要刷就得把 `set_id` 与 `lease_token` 穿过 `embedding` 与 GLM 的调用链，多一条耦合边；而 15 秒一次的全局循环已经在 lease/4 的节奏上覆盖同一个窗口。方案 §2 L1 原本写「重试间隙刷一次」，R1 落地时评审已删掉 `on_attempt` 钩子（`spec-r1-outside-transaction.md` §3-c1），R2 沿用。代价：一次重试连续跑过 15 秒时，心跳由循环负责，调用链自己不再兜底。

### 4.5 心跳写不进去 = 我被抢了（D5）

批量 UPDATE 的 `RETURNING id` 是本进程「续成功」的集合。只写 `WHERE owner = :me` 不够：还要和**本进程预期应该有多少行**对比。但差集**不是结论**，它只是候选：正常收尾的卡也会落进差集（管线写完结态、任务还没从集合里摘掉），所以差集必须回库确认一次状态。

```python
async def _heartbeat_once(self) -> None:
    renewed = await self._sets.renew_leases(
        owner=self._owner, set_ids=list(self._leased), lease_seconds=self.lease_seconds
    )
    lost = set(self._leased) - set(renewed)
    if not lost:
        return
    # 差集回库确认：拿到 status 才知道是「正常收尾」还是「真被抢」
    rows = await self._sets.lease_states(list(lost))
    for set_id, status in rows.items():
        token, task = self._leased.pop(set_id, (None, None))
        if status != "running":
            logger.debug("quiz_set_lease_released", set_id=set_id, status=status)
            continue
        logger.warning("quiz_set_lease_lost", set_id=set_id, owner=self._owner, lease_token=token)
        if task is not None and not task.done():
            task.cancel()      # 让管线在下一个 await 点停下，别再写任何东西
    for set_id in set(lost) - set(rows):        # 行被删了
        self._leased.pop(set_id, None)
```

```sql
SELECT id, status FROM quiz_sets WHERE id = ANY(:set_ids);   -- lease_states
```

三层含义，一层比一层硬：

1. **我没有这一行，而它还是 `running`**：被别人回收后重新认领（`owner` 变了），或已经被判 `interrupted`。两种都不该继续写。
2. **必须立刻停**：`cancel()` 是粗粒度（最迟一个心跳周期 15s 才发现）。细粒度在 §6 的条件写上，每一次计数写都会拿到 0 行并抛 `LeaseLost`。
3. **不能「重试一次再停」**：租约丢了就是丢了，重试只会写出脏数据。重新抢回来是下一轮收敛的事。

为什么差集要回库确认：评审 A1 指出的误报就出在这里。管线正常 `finish()` 之后，行已经 `completed`，`renew_leases` 的 `WHERE status='running'` 续不上，`RETURNING` 为空。若把差集直接当「被抢」，**每次正常收尾都会打一条 ERROR**，日志立刻失去信用。A1 的修法是「done 时把租约从集合里摘掉」（§5.6），但摘与心跳之间有竞态（同一轮事件循环里两个协程都可能先跑），所以再加这一道确认。两道一起才是「不误报也不漏报」。

单条条件写的 0 行在业务侧的处理见 §6.3。

### 4.6 为什么是「在途字典」而不是纯 `owner = :me`（D6）

决定：心跳用 `WHERE owner = :me AND id = ANY(:set_ids)`，`set_ids` 是本进程在途卡的集合。

原因：纯 `owner = :me` 会造出新的永久卡死。管线协程被取消时（`CancelledError`，R4 才接住）没写终态，行还是 `running`；心跳照旧按 `owner` 续租，租约永远有效；收敛看到「租约有效」永远不回收。这张卡停到进程重启为止。

代价与方案 §7 的取舍说清：方案反对「每任务一个定时器」是因为那会把心跳与任务生命周期耦合回去。在途集合有同一个性质（随任务起止），省下的只是协程数（1 个循环 + 1 条 SQL，而不是 N 个定时器）。纯 `owner` 版本省下的也不是耦合，是**一条永远不会被回收的卡**。集合是内存态，进程崩了就没了，这恰好是我们要的：崩了的进程不该再续租。

集合不做正确性依赖，它只回答「我这个进程现在替哪些卡负责」。

> v2 记录：评审 E1 已同意这一支（§0 处置表），所以它不再是待评审项。剩下的代价只有一条，而且是我们想要的：进程崩了以后，集合里那些卡没人替它们续租，它们走「租约过期 → 回收」的正常路径，而不是被一条活着的定时器钉住。

### 4.7 两个数据结构，分工不同

- `self._jobs: set[asyncio.Task]`：本进程创建过的全部管线任务，**强引用**。它存在只为两件事：`asyncio` 只对任务持弱引用（`worker:434-435` 的注释），不留一份强引用任务可能在 GC 时被回收；以及关停时按这一个集合取消全部在途（评审 A2 的根因就是这里原本有两套集合）。
- `self._leased: dict[set_id, tuple[lease_token, asyncio.Task]]`：已认领的卡与令牌。心跳读它的键，丢租约时按 `set_id` 取消对应任务，条件写用它比对令牌。`_pipeline` 进入时登记、`finally` 里摘除（评审 A1）。

两者是**重叠**而不是互斥的：一张在跑的卡既在 `_jobs` 里（生命周期），也在 `_leased` 里（租约账）。别把它们合并成一个，两个问题的答案不一样：一个是「怎么让任务别被 GC 掉、关停时怎么全取消」，另一个是「我手上还握着哪些租约」。

读改写在同一个事件循环 step 内完成，检查与写入之间没有 `await`，所以不需要锁。写进注释，别让后人加锁。

---

## 5. 收敛循环（reconcile）

### 5.1 一轮做三件事，顺序固定

`reconcile_once()` 每轮固定发三条语句，顺序不能换：

1. **收尾** `finish_satisfied()`：租约过期但产物已够数的 `running` → 终态
2. **回收** `reclaim_expired()`：其余租约过期的 `running` → `pending`（带退避）或 `interrupted`
3. **派发** `dispatch()`：认领一批 `claimable`（受并发上限约束，见 §5.6）

顺序的理由：1 与 2 的候选集重叠（都是「租约过期 + running」），先收尾才能救回「题已经出齐、只是死在写终态之前」那一类（审计 §2.2 收尾行）。反过来，2 会把这些卡打回 `pending` 重跑一遍，虽然 R1 的 `_save_quiz` 查重（`:1437-1455`）能挡住重复题，但白烧一轮额度。

派发放在最后：前两步会腾出并发名额。

方案 §2 的第 4 件事（`failed` 且次数没到上限 → `pending` + 退避）R2 **不做成单独一条语句**，它折进了第 3 步的认领条件：`status = ANY(:claimable)` 已经包含 `failed`，`auto_retries_used < :auto_retry_limit` 就是那个上限，`next_visible_at` 是那个退避（只有回收才写它）。理由与代价值得单独说：现在的自动重试只有 1 次且立刻跑（`worker:132-148`），加退避会把用户看得见的重试推迟几十秒，而「上游 429 立刻重试」这个真问题已经由 R1 的 `call_with_policy` 退避解决。是否同意见 §12 第 4 条。

### 5.2 收尾

```sql
UPDATE quiz_sets AS q
   SET status = 'completed',
       generated_count = s.n,
       completed_at = now(),
       owner = NULL,
       lease_expires_at = NULL
  FROM (SELECT set_id, count(*) AS n FROM quizzes GROUP BY set_id) AS s
 WHERE q.id = s.set_id
   AND q.status = 'running'
   AND COALESCE(q.lease_expires_at, '-infinity'::timestamptz) < now()
   AND s.n >= q.requested_count
RETURNING q.id, s.n;
```

四个决定：

- **判据是 `count(*)`，不是 `generated_count` 列**。列会撒谎（审计 #5、`worker:261` 在题落库之后才写），产物行不会。R3 会把 `generated_count` 正式改成推导值，R2 在这里先按推导判，顺便把列修正成真值（`generated_count = s.n`）。
- **`COALESCE(...)` 与 §5.3 的写法逐字一致**。收尾和回收是同一批候选（「租约没人续的 running」），两处的过期判据必须一模一样，否则会出现「收尾看不到、回收看得到」的漏判集合。这一条是评审 A3：原来收尾写成裸 `lease_expires_at < now()`，NULL-running 的行永远进不了收尾候选，又变成永久卡死。§2.5 定了 NULL 当过期，两处就都用同一个表达式。
- **必须带过期条件**。没有这一条，正在跑的管线会被外部抢先改成 `completed`，它下一次 `finish()` 拿到 0 行、按 §6.3 抛 `LeaseLost`，日志里看起来像「健康的卡丢了租约」。
- **只处理 `>= requested`**。`0 < n < requested` 属于「还缺题但人没了」，交给第 2 步重试。

**这个判据在 R2 阶段是过宽的，写进注释。** R2 没有 `UNIQUE(set_id, slot)`（R3 才有），R1 的查重只按 `(set_id, question)` 判（`quiz_generation_service:1437-1455`），题干换一个说法就能再进一行。于是 `requested=5` 的卡可能真有 6 行，`6 >= 5` 成立，被判 `completed`。R2 接受这个过渡态：它比「永远 running」好，而且多出来的那行不会丢（详情接口照旧把它列出来）；R3 的唯一约束会把第二行变成 `IntegrityError`，按方案 §7 视为已完成。别在 R2 里为此加「`n == requested` 才收尾」的判断：那会让 6 行的卡永远收不了尾，比过宽更坏。

### 5.3 回收

```sql
UPDATE quiz_sets
   SET status = CASE WHEN lease_reclaims + 1 >= :limit THEN 'interrupted' ELSE 'pending' END,
       lease_reclaims = lease_reclaims + 1,
       next_visible_at = CASE WHEN lease_reclaims + 1 >= :limit
                              THEN next_visible_at
                              ELSE now() + make_interval(secs => (:lease_seconds * (lease_reclaims + 1) / 2)::int)
                         END,
       owner = NULL,
       lease_expires_at = NULL,
       error_message = CASE WHEN lease_reclaims + 1 >= :limit
                            THEN '上次生成中断'
                            ELSE error_message END,
       completed_at = CASE WHEN lease_reclaims + 1 >= :limit THEN now() ELSE completed_at END
 WHERE status = 'running'
   AND COALESCE(lease_expires_at, '-infinity'::timestamptz) < now()
RETURNING id, status, lease_reclaims;
```

- `SET` 里所有表达式看的是**旧行**，所以 `lease_reclaims + 1` 在四处一致。`CASE` 让「回 pending 还是判死」「退避多少」「写不写 error_message」在一条语句里一起决定。
- 过期判据与 §5.2 逐字一致（评审 A3）。不写 `lease_expires_at IS NOT NULL`：那会把 NULL-running 的行挡在回收之外，与 §2.5 的口径冲突。
- 达到上限时写 `'上次生成中断'`，与现有 `recover_stale_sets`（`worker:368`）给用户的文案一致，前端不用改。
- 上限取 `LEASE_RECLAIM_LIMIT = 3`。算式：每轮回收的可见延迟是 `lease(60) + reconcile(0…30) + backoff(30n)`，n=1..3 合计约 `90+30 + 90+60 + 90+90 ≈ 7.5 分钟`。

**这个上限防的不是烧钱。** 回收本身不烧钱：已出的题留在库里（R1 的查重挡住重复行），回收只是把卡放回待处理。它防的是**崩溃循环**：某张卡每次被认领都把 worker 带走（OOM、网关返回一个能把进程弄死的载荷），进程反复重启，别的卡一直看不到终态。3 次是「一次抖动该被覆盖、确定性崩溃不该无限重跑」的估值。为什么不是 1：一次 OOM 抖动就把卡永久判死太狠。为什么不是 10：7.5 分钟已超出用户会刷新页面的耐心窗口，而每次重跑都要把进程再杀一遍。判死之后的出路是用户点「补全」，§6.6 会把计数器归零。**这个数待评审**（§12 第 1 条）。

### 5.4 `running → pending` 是新的迁移边

`domain.py:41-52` 的迁移表里没有 `(running, pending)`，`transition()` 会直接拒（`quiz_set_service:97-106`）。R2 必须加上这一条，否则「回收」只能做「判死」，「重试」这条腿就是断的。

同步要改的还有两处「状态只有一个写入点」的说法：

- `quiz_set_service.py:1-21` 文件头（「`transition()` 是唯一能改 `status` 的地方」）
- `storage/models.py:333-337` 的 `QuizSet` docstring（「状态只有 `services/quiz_set_service.py` 的 `transition()` 一个写入点」）

改后的口径：**`status` 只有同一个模块里的三条写入 SQL 能改**，各自带自己的守卫判据，都不接受「无条件的 `WHERE id = :id`」：

| 写入 SQL | 守卫判据 |
|---|---|
| `transition()`（业务与接口路径，含 `finish` / `_fail_quietly`） | `status = ANY(:allowed_from)` + `lease_token = :token` + `status='running'` + 租约未过期 |
| `claim()` / `claim_next()`（认领） | `status = ANY(:claimable)` + 可见时间已到 + 自动重试次数未满 |
| `reclaim_expired()`（回收） | `status='running'` + 租约已过期（不带 `owner`，也不带 `lease_token`） |

（`mark_manual_retry`（§6.6）也写 `quiz_sets`，但它不改 `status`、不碰租约三列，只改可见时间与回收计数，所以不在上面「改状态的三条」里。）

这三行不是文档里的措辞，要落进 `domain.py` 的迁移表旁边（评审 B3）：一行注释说明「三条写入 SQL 各自的守卫」，让下一个改迁移表的人先看到守卫清单，而不是先去翻 `quiz_set_service`。c1 交付这一行。

### 5.5 为什么回收用批量 SQL，而不是逐卡 `transition`（D7）

逐卡写法是「先 `SELECT id` 挑候选，再对每个 id 发一条条件 UPDATE」。评审可以接受（每条 UPDATE 自带 `lease_expires_at < now()`，读到的候选被刷新后自然影响 0 行），但有两个实打实的成本：

1. 每张卡两次往返。收敛每 30 秒跑一次，卡多的时候这个循环本身就成了噪音。
2. 「回 pending 还是 interrupted」依赖 `lease_reclaims + 1 >= limit`。逐卡写要先读回 `lease_reclaims` 再在 Python 里比较，那才是真正的「先查后改」。`CASE` 版本在一条语句里原子决定。

代价是 `status` 多了一个写入方。R2 用一条测试把这个代价钉住：`reclaim_expired()` 只产出 `running → pending` 与 `running → interrupted` 两种结果，两者都在 `QUIZ_SET_TRANSITIONS` 里。

### 5.6 派发、并发上限、任务生命周期

管线只有两个入口，认领成功之后合成一条路：`_pipeline(claim)` 负责登记、跑、摘牌。

```python
def _track(self, task: asyncio.Task, set_id: str) -> None:
    """登记一个管线任务：强引用 + 结束时摘引用 + 异常落日志。

    回调必须做两件事，缺一不可（评审 F1）：
    1. 从 _jobs 摘掉，集合才不会无限增长；
    2. 后台任务没人 await，异常不在这里落地就只剩 asyncio 的
       "Task exception was never retrieved"，排障要的那条日志就没了。
       文案沿用现状（worker:455-466）的 quiz_set_generation_crashed，不改名。
    """
    self._jobs.add(task)                       # asyncio 只对任务持弱引用（worker:434-435）

    def _done(finished: asyncio.Task) -> None:
        self._jobs.discard(finished)
        if not finished.cancelled() and finished.exception() is not None:
            logger.error(
                "quiz_set_generation_crashed",
                set_id=set_id,
                error=str(finished.exception()),
            )

    task.add_done_callback(_done)

def schedule(self, set_id: str) -> None:
    """接口排期：create_task 后立刻返回。判重不在这里，在 claim（§7.2）。

    保持同步函数（与现状 worker:439 的 schedule_generation 同形）：调用点是
    api/quiz_sets.py:214 与 :270，它们在请求里不该 await 出题。函数体没有 await。
    """
    try:
        task = asyncio.create_task(process_quiz_set(set_id))   # 模块属性查找，测试可替换
    except RuntimeError:
        logger.warning("quiz_set_generation_not_scheduled", set_id=set_id); return
    self._track(task, set_id)

async def process_quiz_set(self, set_id: str) -> None:
    claim = await self._sets.claim(
        set_id, owner=self._owner, lease_seconds=self.lease_seconds,
        auto_retry_limit=AUTO_RETRY_LIMIT,
    )
    if claim is None:
        logger.info("quiz_set_not_claimable", set_id=str(set_id)); return
    await self._pipeline(claim)

async def _dispatch_once(self) -> int:
    dispatched = 0
    while self.running and await self._sets.running_count(self._owner) < self.max_concurrency:
        claim = await self._sets.claim_next(
            owner=self._owner, lease_seconds=self.lease_seconds,
            auto_retry_limit=AUTO_RETRY_LIMIT,
        )
        if claim is None:
            break
        self._track(asyncio.create_task(self._pipeline(claim)), claim["id"])
        dispatched += 1
    return dispatched

async def _pipeline(self, claim: dict) -> None:
    set_id, token = claim["id"], claim["lease_token"]
    task = asyncio.current_task()
    self._leased[set_id] = (token, task)
    try:
        await self._run_pipeline(set_id, token, claim["requested_count"])
        again = await self._claim_auto_retry(set_id)   # 原 worker:132-148 的判定与认领
        if again is not None:
            self._leased[set_id] = (again["lease_token"], task)
            await self._run_pipeline(set_id, again["lease_token"], again["requested_count"])
    finally:
        # A1：任务与租约必须一起摘。只摘 task 会让心跳继续对已收尾的卡续租，
        # renew_leases 续不上 → RETURNING 为空 → 每轮都误报一条 lease_lost
        self._leased.pop(set_id, None)
```

```sql
SELECT count(*) FROM quiz_sets WHERE status = 'running' AND owner = :owner;   -- running_count
```

- **`finally` 里摘租约，`_track` 的回调里摘引用 + 落异常**。评审 A1 说的是回调漏了 `pop`；根因是「任务的结束」和「租约的结束」被写成两个地方。租约放 `_pipeline` 的 `finally`（同一栈帧，不会漂），引用与异常放 `_track` 的回调（F1：现状 `_done` 就在做这两件事，别在重构时丢掉第二条）。
- **`LeaseLost` 不会走到 `quiz_set_generation_crashed`**。它在 `_run_pipeline` 外层就被接住并 `return`（§6.3），所以那条 ERROR 只对应真异常。这一点要写进注释，否则后人看到 ERROR 会误以为租约断了。
- **上限从库里数，不从内存集合数**。收敛的判据必须来自数据（level-triggered），内存集合只用于心跳。`owner = :owner` 让每个进程只数自己的，多进程部署时不会互相饿死。
- `QUIZ_WORKER_MAX_CONCURRENCY` 默认 **1**，与现状等价（现在 `poll_pending_sets` 就是一张卡跑完再跑下一张，`worker:381-384`）。R2 不给这个数加野心：翻倍就是翻倍的上游并发，那是另一件事。
- 默认 1 时，「串行」由这个上限表达，而不是由「在收敛循环里 `await` 管线」表达。这是 R2 与现状最关键的形状差别：**收敛循环一秒都不能被管线挡住**（现状 `worker:384` 会挡住几分钟，那正是「常驻收敛」与「启动扫一次」等价的原因）。

**cap=1 的停摆要可观测，并且带处置指引**（评审 C3 + F3）。`running_count >= cap` 时，若某张卡的租约一直有效、管线卡在一个很长的单步上（上界 5400s，§1.3），收敛不会派新卡，也不会回收它（租约有效），整个 worker 停摆。这不是 bug，是 cap=1 加「单步很长」的必然结果，取舍在 §12 第 5 条。R2 只要求它**不留哑**：`reconcile_once` 的日志带 `cap` 与 `running`（附录 C），另外记一条节流警告。

```python
# 只影响日志，不参与任何判据。连续 3 轮（约 90s）都顶满才记一条。
# 看到这条 warning 就是该做决定的时候：提 cap（多花上游并发），
# 还是加单题绝对 deadline（§12 第 3 条）。两者都不在 R2 范围里。
if running >= self.max_concurrency:
    self._cap_blocked_rounds += 1
    if self._cap_blocked_rounds == 3:
        logger.warning("quiz_worker_cap_starved", cap=self.max_concurrency,
                       running=running, leased=list(self._leased))
else:
    self._cap_blocked_rounds = 0
```

为什么是「连续 3 轮」：cap 顶满本身是正常的（只有一张卡时就该顶满），连续 90 秒还顶满才说明那张卡卡住了。这个计数器只在内存里，进程重启就归零，留着也不影响任何判据。

### 5.7 循环骨架与两种周期

```python
async def start(self) -> None:
    self.running = True
    self._owner = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
    heartbeat = asyncio.create_task(self._heartbeat_loop())
    try:
        await self.reconcile_once()          # 启动立刻一轮（原来 recover_stale_sets 的位置）
        last = time.monotonic()
        while self.running:
            now = time.monotonic()
            if now - last >= self.reconcile_period:      # 30s
                await self.reconcile_once()
                last = now
            await self._dispatch_once()                  # 每 poll_interval（5s）
            await asyncio.sleep(self.poll_interval)
    finally:
        self.running = False
        heartbeat.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await heartbeat
```

一个循环里两个周期：回收/收尾每 30 秒（与租约同量级），派发每 5 秒（沿用现有 `quiz_worker_poll_interval_s`，用户点「补全」后 5 秒内开始跑）。

`last` 这个时间戳是**节流器**，不是「上一轮的结果」。漏掉一轮没有影响，下一轮从数据全量重算。判据与结果一个都不留在内存里，这是 level-triggered 的定义。

为什么不是两个协程：两个循环要共享 `running` 与在途集合，还要在关停时按序取消，收益只是把 `if now - last >=` 一行省掉。

### 5.8 为什么 `_save_quiz` 不在这三条语句里

`_save_quiz`（`quiz_generation_service:1433-1465`）写的是 `quizzes` 表，不是 `quiz_sets`。方案 §7 已裁决：产物行条件写 + 撞 `UNIQUE(set_id, slot)` 视为已完成，放 R3。R2 的守卫只覆盖 `quiz_sets`，残留窗口见 §6.5。

### 5.9 启动扫一次为什么只是补充

`start()`（§5.7）先跑一次 `reconcile_once()`，之后每 30 秒一轮。这一次扫描**不承担正确性**，原因有三条：

1. **kill -9 后立刻重启时它什么都捞不到**。这时租约还剩 0…60s，`lease_expires_at < now()` 不成立，回收条件不满足。恢复的 90 秒里有 60 秒就是这段「等租约自然到期」，启动扫一次一秒都省不下来。
2. **它只能省下「过期之后到下一轮之间」的那一段**，最长 30 秒。少了它，卡片多等半分钟；多了它，恢复时延的上界不变。
3. **它不能有独立的判据**。如果启动扫一次用「心跳早于 now-600s」这种专用条件（现状 `worker:363`、`quiz_set_service:226`），就又出现了「两个钟」：常驻循环按 `lease_expires_at` 判，启动按 `heartbeat_at` 判，两边各自演化。所以它调用的是同一个 `reconcile_once()`，一条语句都不多写。

真正的「立刻恢复」靠的是关停时置过期（§8）：SIGTERM 之后下一次启动的第一轮扫描就能接到手，不用等 60 秒。

---

## 6. 条件写

### 6.1 要改的具体位置

| # | 位置 | 现在 | R2 改成 | 影响 0 行时 |
|---|---|---|---|---|
| 1 | `quiz_set_service._write:157` | `WHERE id = :set_id`，只有 `allowed_from` 非空才加状态条件（158-160） | 新增 `lease_token` 参数；非空时追加 `AND status = 'running' AND lease_token = :lease_token AND lease_expires_at > now()` | 返回 0，交给各行调用方 |
| 2 | `quiz_set_service.update_fields:120-122` | 返回 `None` | 返回受影响行数 | 0 → 抛 `LeaseLost` |
| 3 | `worker:220-222` | 每题开始刷心跳 | 整段删除（心跳归 §4.1） | — |
| 4 | `worker:241-246` | `failed_count` + `error_message` + `heartbeat_at` 无条件写 | 传 `lease_token`，删掉 `heartbeat_at` | 0 → `LeaseLost` |
| 5 | `worker:261-265` | `generated_count` + `heartbeat_at` 无条件写 | 同上 | 0 → `LeaseLost` |
| 6 | `quiz_set_service.finish:234-244` | 只有 `allowed_from=(running,)` | 传 `lease_token` | 返回 `False` → 记 `quiz_set_finish_rejected`，不再重试 |
| 7 | `worker:273-283` | 丢弃 `finish` 返回值 | 检查返回值 | 同上 |
| 8 | `worker._fail_quietly:333-344` | 无令牌 | 传 `lease_token`；`False` 只记日志 | 记 `quiz_set_fail_rejected` |
| 9 | `worker:235` | `except Exception` 吞掉一切 | 前面插 `except LeaseLost: raise` | 让 `LeaseLost` 冒到外层，整批停 |
| 10 | `worker:284` | 外层 `except Exception` → `_fail_quietly` | 前面插 `except LeaseLost` 分支：`warning` + `return` | 不尝试写终态 |
| 11 | `quiz_generation_service._save_quiz:1433-1465` | 裸 INSERT（R1 加了查重） | **R2 不改**，R3 做 | 见 §6.5 |

`_WRITABLE_FIELDS`（`quiz_set_service:57-71`）**不放开** `owner` / `lease_token` / `lease_expires_at` / `lease_reclaims` / `next_visible_at` / `manual_next_visible_at`。它们只能由六个专用方法写：`claim` / `claim_next` / `reclaim_expired` / `renew_leases` / `expire_leases` / `mark_manual_retry`（§6.6）；`update_fields` 收到它们直接 `ValueError`（`_write:149-150` 已有这条检查）。

### 6.1.1 两套判据的分工（D2，别让后人以为「所有写都带 token」）

上表的 11 处里，只有 9 处带 `lease_token`。分工是**故意**的，要写成表：

| 判据 | 守卫的是什么 | 用在哪 |
|---|---|---|
| `status='running' AND lease_token = :token AND lease_expires_at > now()` | **持有者自己的写**：我有没有资格改这一行 | 计数、`finish`、`_fail_quietly`、`update_fields`、`transition` |
| `status='running' AND COALESCE(lease_expires_at,'-infinity') < now()` | **收敛对「没人续租的行」动手**：这笔租约是不是已经死了 | 收尾（§5.2）、回收（§5.3） |
| `status='running' AND owner = :me AND id = ANY(:ids)` | **心跳**：这些卡还在我的名下吗 | `renew_leases` |
| `status='running' AND owner = :me` | **关停**：我名下还有哪些租约要主动作废 | `expire_leases` |

为什么收敛不带 `lease_token`：收敛要判的是「这笔租约有没有人续」，不是「我是哪一次认领」。它压根不知道那个令牌，要带就得先 `SELECT` 一行读令牌再写，那正是 §3.3 否掉的「先查后改」。令牌是**持有者的凭证**，不是**旁观者的判据**。

第一行里的 `lease_expires_at > now()` 不需要 `COALESCE`：NULL 与任何值比较都是 NULL，`> now()` 不成立，写入影响 0 行。这正是想要的语义，没有租约就没有持有者。与 §5.2/§5.3 的 `COALESCE(..., '-infinity') < now()` 是同一个口径的两个方向，不是两套规则。

这一节也是评审 B3 要的「定义只写一次」。行文里不再出现「受守卫的 SQL」这种没定义的词，一律直接说是哪一条写入。

### 6.2 `WHERE status = 'running'` 指的是旧值

`UPDATE ... SET status = 'completed' ... WHERE status = 'running'` 在 PostgreSQL 里是对的：`WHERE` 与 `SET` 的右值都读旧行。所以 `finish()` 既写终态又要求前态是 `running`，两件事一条语句成立。写进注释，这是被问得最多的一句。

### 6.3 写不进去时业务怎么办（D8）

决定：**抛 `LeaseLost`，立刻停，不重试、不写终态、不继续下一题。**

```python
# services/quiz_set_service.py
class LeaseLost(RuntimeError):
    """这条卡已经不是我持有的那一次认领：租约过期，或被别人重新认领。

    继承 RuntimeError 而不是 AppException：它不是给用户看的错误码（那是
    NotFoundException 的位置），也不是上游故障（那是 UpstreamError），
    是「我的写入被条件挡住了」这个内部竞态。
    """
```

- 为什么不是 `NotFoundException`：语义不同。404 是「卡被删了」（R1 已让 `_save_quiz` 的外键违例转 404），而租约丢失时卡还在，只是换了主人。混成一个会让「删卡」与「被抢」在日志里无法区分。
- 为什么不是「静默 return」：静默之后 `_run_pipeline` 的 `for index in range(missing)` 会继续下一题，每题都白调一次 LLM 再被挡一次。异常是唯一能让整批停下的形状。
- 为什么不在 `_fail_quietly` 里再试一次：终态写入同样被条件挡住（`transition` 也带令牌），重试注定 0 行。日志里留一条，收敛循环会接手这张卡。

#### 6.3.1 钱算谁的（D1）

**不记账是正确的，写成不变式。** `LeaseLost` 停手时，这一轮已经调过 LLM、结果没有落库、计数没有写。这并不是「漏了记账」，而是唯一诚实的结果：

- 这张卡已经不归我了。写 `generated_count`、写 `failed_count`、写终态，都是在替新的持有者撒谎。审计 #3 的「状态撒谎」就是这么来的。
- 那一轮花掉的钱没有对应产物，所以**没有任何可写的数字能表达它**。写一条「浪费 1 次调用」的计数列，会在卡被重试后与真实产出混在一起（`generated_count` 是给用户看的），正是 I1 要禁止的重复真相。
- 沉没成本不回收：`LeaseLost` 之后不重试、不补偿、不给用户看。

可观测性用一条日志补，不加列：

```python
logger.warning(
    "quiz_set_lease_lost_spend",
    set_id=set_id,
    lease_token=token,
    generated_this_claim=generated,      # 本次认领期间已落库的题数
    requested=requested,
    stage="count_write",                 # 停在哪一类写入上
)
```

它回答的是「这次被抢，白花了多少」，排障与估算额度浪费都够用，且不进入任何判据。

#### 6.3.2 停在哪一层

| 写入点 | 0 行时的动作 |
|---|---|
| `update_fields`（计数） | 抛 `LeaseLost`；`worker:235` 前面插的 `except LeaseLost: raise` 让它穿出单题循环 |
| `finish` | 返回 `False`，记 `quiz_set_finish_rejected`，**不抛**：卡已经是终态了，抛出去只会在外层再失败一次 |
| `_fail_quietly` | `False` 只记 `quiz_set_fail_rejected`，不抛（它本身就是兜底路径） |
| `_run_pipeline` 外层 | `except LeaseLost` → 记 `quiz_set_lease_lost_spend` 后 `return`，**不写终态** |

### 6.4 现有测试要跟着改（机械改动，别漏）

`lease_token` 作为**必填**关键字参数，会让所有直接调 `finish` / `update_fields` 的测试报 `TypeError`。不给默认值 `None` 是故意的：默认值等于留一个「忘了传 = 无条件写」的洞。

| 文件 | 行 |
|---|---|
| `tests/test_quiz_set_service.py` | 153、226、234、261、365、455（`finish`） |
| `tests/test_quiz_set_worker.py` | 242、285、434、439、443（`finish`）、438（`update_fields`） |
| `tests/test_quiz_sets_api.py` | 568、587（`finish`） |

统一改法：先在测试里 `claim` 拿到令牌，再把令牌传下去。给每个测试文件加一个小助手 `async def _claim(sets, set_id) -> int`，避免每处都写一遍 `claim` 的五参数。

### 6.5 残留窗口（写进 R3 的入口条件）

R2 的守卫只覆盖 `quiz_sets`。旧持有者在 `quizzes` 表上的 INSERT（`_save_quiz:1457`）在 R2 之后仍然无条件成功。方案 §7 已裁决 R3 做，理由是「单进程协程模型下『旧持有者冻结后恢复』是伪场景」；R2 之后仍然成立的唯一真实场景是「心跳循环发现丢租约 → `cancel()`」到管线真正停下之间的一个 `await` 窗口，最长一个单步。R3 的 `INSERT ... SELECT ... WHERE 仍持有租约` 加 `UNIQUE(set_id, slot)` 会把它关掉。

### 6.6 用户手动重试要归零 `lease_reclaims`（A4）

§2.2 写了「`fill_failures` 归零 `lease_reclaims`」，落地点在这里，别只写在表里。

不加这一条会怎样：一张卡因为抖动把 `lease_reclaims` 数到 3 被判 `interrupted`，用户点「补全」，重跑又抖一次 → 回收时 `3 + 1 >= 3` 立刻再判死。用户点多少次都在第 0 轮被回收，**永久锁死在上限**。

位置：`quiz_set_service.fill_failures`（`:393-405`），在 402-403 的状态校验之后、返回 `_summary(row)` 之前，用同一个 session 调一个新的专用方法：

```python
# services/quiz_set_service.py —— 与 claim / reclaim_expired 并列的第四条写入 SQL
async def mark_manual_retry(self, set_id: str, session=None) -> int:
    """用户点「补全/重试」：立刻可见 + 自动回收计数归零。

    不走 update_fields：那两个列（manual_next_visible_at / lease_reclaims）在
    _WRITABLE_FIELDS 之外，只有本方法能写（§6.1）。
    时间在 SQL 里算（§1.4），Python 不传任何时间值。
    """
```

```sql
UPDATE quiz_sets
   SET manual_next_visible_at = now(),     -- 立即可见：退避窗口挡不住人（方案 §2）
       lease_reclaims = 0
 WHERE id = :set_id
   AND status = ANY(:fillable)             -- partial / failed / interrupted
RETURNING id;
```

四条要注意：

1. **`manual_next_visible_at` 与 `lease_reclaims` 必须在同一条语句里**。分两条就出现「计数器归零了但卡还看不见」，用户点完没反应，会再点一次。
2. **时间用 `now()`，不从 Python 传**（§1.4）。这一条写在 `_write` 调用的注释里：`manual_next_visible_at` 属于租约时间列，SQL 里算。
3. **归零而不是减一**：这个数记的是「连续」自动回收次数，用户手动介入打断连续性，从 0 重数。
4. **不归零 `auto_retries_used`**：那是自动重试策略的额度，现在用户手动重试也会计一次（`worker:158-160` 的既有语义），R2 不改它。改了会让「自动重试还剩几次」与用户的点击混成一个数，正是 §2.3 要避免的混淆。

0 行（卡在这两句之间变成 `running`，或已被删）→ 不报错，返回当前快照，见 §7.3。

---

## 7. 排期判重

### 7.1 现状：两次排期各自 `create_task`

`schedule_generation`（`worker:439-466`）无条件 `asyncio.create_task`（`:447`），调用方两处：

- `api/quiz_sets.py:214`：`POST /api/quiz-sets` 建卡之后
- `api/quiz_sets.py:270`：`POST /api/quiz-sets/{id}/fill-failures`（「补全」与「重试」共用）

加上收敛派发，同一张卡在一个进程里可以被排期三次：接口一次、接口再一次（连点）、轮询一次。

### 7.2 决定：认领本身就是判重（D9）

不加进程内判重集合，也不在 `schedule_generation` 里查「是否已在跑」。理由分三层：

1. **闸必须在库里**。`schedule_generation` 之后的第一个动作就是 `claim`，而 `claim` 的 `status = ANY(:claimable)` 是一条 SQL 里的原子判定。第二次排期的代价是一次影响 0 行的 UPDATE 加一条 info 日志。
2. **内存集合会骗人**。它在 `--reload` 与多进程下不共享；任务被取消时 `finally` 可能来不及跑（`CancelledError` 的路径 R4 才接住），集合里会留一条永久的幽灵。把正确性押在会脏的缓存上，正是 R2 要消灭的那类 bug。
3. **「第二次已开始的 `_run_pipeline` 读到旧快照」不会发生**。`process_quiz_set`（`worker:124-130`）的形状是「先 `claim`，`False` 就返回」，管线只在认领成功之后才跑。要让第二个管线跑起来，就必须有第二次成功的认领，而 `claim` 的 `FOR UPDATE` 加条件重检已经挡住了。方案 §7 末尾担心的那条，验收里用「连点两次只跑一次」直接钉住（§9.4 第一行的第二条断言，注意它是回归锁不是新行为）。

`_leased` 字典（§4.6）**不是判重用的**，代码注释要写明，否则后人会拿它当锁。

### 7.3 一个副作用要接受

连点两次「补全」时，第二次的 `fill_failures`（`quiz_set_service:393-405`）可能读到还没被认领的 `partial`，于是也写一次 `manual_next_visible_at`、也排一次期。第二次认领 0 行，无害。

如果第二次读到的已经是 `running`，现在会抛 400（`:402-403`）。R2 改成：0 行或状态已经变了就**返回当前快照**，不报错。理由：用户连点的第二次要的是「已经在跑了」，不是一条红色报错。

---

## 8. 优雅关停的最小部分

R4 才做完整的关停（在途集合 + 主动 cancel + `CancelledError` 收尾 + grace）。R2 只做一段：**关停时把本进程的租约显式置过期**，否则 SIGTERM 之后下一次启动要白等 60 秒。

### 8.1 代码

`services/quiz_set_service.py` 新增：

```python
async def expire_leases(self, owner: str) -> int:
    """关停时把本进程还持有的租约置到过去。

    不写终态（status 不动）：管线可能还活着，由 R4 的取消路径负责写；R2 只
    保证「下一个进程的第一轮收敛立刻接手」，不用等 lease 自然到期。
    """
```

```sql
UPDATE quiz_sets
   SET lease_expires_at = now() - interval '1 second'
 WHERE status = 'running'
   AND owner = :owner
   AND lease_expires_at > now()
RETURNING id;
```

`workers/quiz_generation_worker.py` 新增 `async def shutdown(self)`。现状有**两处来源**的在途任务，评审 A2 指出的缺口就是只收拾了一处。R2 的做法不是补一条 cancel，而是先把两处合成一处：

现状有两套集合，语义重叠但谁都不全：

| 集合 | 谁创建 | 现状关停会不会处理 |
|---|---|---|
| 模块级 `_background_jobs`（`worker:436`） | `schedule_generation`（接口排期，`api/quiz_sets.py:214`、`:270`） | **不会**。`main.py:66-69` 只 cancel `worker_task`，这个集合既不取消也不 await |
| 收敛派发的任务 | R2 新增的 `_dispatch_once` | 旧文档只写了这里，等于还是漏一套 |

R2 的处置是把「谁创建」抹平，`shutdown` 只认两类成员，与来源无关：

```python
async def shutdown(self) -> None:
    self.running = False                                  # 循环自己会退出
    for task in list(self._jobs):
        task.cancel()                                     # 在途管线：立刻停，别写半截
    await asyncio.gather(*self._jobs, return_exceptions=True)   # 等它们真的停下
    self._jobs.clear()
    self._leased.clear()
    await self._sets.expire_leases(self._owner)            # 最后才置过期
```

`_jobs` 是本进程创建过的全部管线任务（§4.7），**一个集合**，与它是「接口排期」还是「收敛派发」无关。这就是 A2 的修法：不是给 `_background_jobs` 补一条 cancel，而是把两套集合合成一套，让「漏一套」在结构上不可能。`_background_jobs`（`worker:436`）在 c2 里改成 `self._jobs`。

顺序不能换：**先 cancel 再等，最后置过期**。反过来（先置过期）会让还在跑的管线在下一个条件写上拿到 0 行并抛 `LeaseLost`，白写一条 `lease_lost` 日志，而它的收尾本来就该由取消路径负责（R4）。

`main.py` 的 lifespan 改四处：

1. `worker = None` 提到 `worker_task = None` 旁边（现在 `worker` 是 `try` 块里的局部变量，`:56`，出块就没了）
2. `:66-69` 取消 `worker_task` 之后、`:71` `drain_background_writes()` 之前，插入 `await worker.shutdown()`
3. 顺序必须是「取消循环 → 取消在途 → 置过期 → drain → `close_db()`」。置过期要用连接，必须赶在 `close_db()`（`:74`）之前
4. `Worker.stop()`（`worker:404-406`）保留，它只翻 `running` 标志；`shutdown()` 是新的、可 await 的那个。两者别合并：`stop()` 被测试与脚本同步调用。

### 8.2 措辞纠正

评审 §1「优雅关停」点过的坑，照抄进注释：**单进程关停时没有「下一轮收敛」**。置过期只是让**下次启动的第一轮 `reconcile_once()`** 立刻接手。别在注释里写「等下一轮收敛」，那会让人以为关停时有别的进程兜底。

### 8.3 为什么不在关停时写 `failed`

写终态会撒谎。SIGTERM 时管线可能正在写最后一题，`failed` 与随后落库的题行会互相矛盾。R2 只把租约置过去，语义是「我不管了，谁接手谁负责」，与 `owner` 置空的语义一致。`CancelledError` 收尾归 R4。

---

## 9. 验收

全部要在**杀进程**的条件下能复现，不是「点一下看起来对」。

新测试文件：`backend/tests/test_quiz_set_lease.py`（`pytest.mark.integration`，真 PostgreSQL，`_StubGeneration` 抄 `test_quiz_set_worker.py:53-101`）。

参数全部按比例缩小：`lease_seconds=2`，于是 `heartbeat=0.5s`、`reconcile=1s`。断言写的是**关系**（`lease_token` 增了、`status` 离开了 `running`），不是绝对秒数。

下面的片段用 `fetch_one` 表示「取一行」，本仓库的 `tests/notebook_test_utils.py` 只提供 `fetch_all` / `fetch_scalar` / `execute`（`:48`、`:55`、`:62`），落地时写成 `(await fetch_all(db, sql, params))[0]`。

### 9.1 `kill -9` 后 90 秒内自动恢复

**进程内（确定性）**：`test_reconcile_reclaims_expired_lease`

```python
# 手工造一张「刚被杀」的卡：running + owner 指向别的进程 + 租约已过期
await execute(db, """UPDATE quiz_sets SET status='running', owner='dead:1:deadbeef',
                     lease_token=1, lease_expires_at=now() - interval '1 second'
                   WHERE id=:id""", {"id": sid})
await worker.reconcile_once()
row = await fetch_one(db, "SELECT status, owner, lease_reclaims, next_visible_at FROM quiz_sets WHERE id=:id")
# 断言（外观可观测量，不是内部调用）
assert row["status"] == "pending"
assert row["owner"] is None
assert row["lease_reclaims"] == 1
assert row["next_visible_at"] > now()
```

**真进程（人工，必须做一次）**，命令按 Windows 本机写：

```powershell
cd E:\code\final-speedrun\backend
$env:QUIZ_WORKER_POLL_INTERVAL_S = "1"
# 不加 --reload：它会把代码跑在子进程里，杀父进程杀不掉子进程，「进程死了」这个条件就没了
.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000
```

1. 另开一个窗口 `POST /api/quiz-sets`（`requested_count=5`），等到 `status=running`
2. 记下 `SELECT id, owner, lease_token FROM quiz_sets ORDER BY created_at DESC LIMIT 1`
3. 杀掉 uvicorn 的进程：`Stop-Process -Id <pid> -Force`（`TerminateProcess`，等价 `kill -9`，不跑任何清理）
4. 立刻用同一条命令重启
5. 每 5 秒查一次，秒表从第 3 步开始：

```sql
SELECT status, owner, lease_token, lease_reclaims, lease_expires_at FROM quiz_sets WHERE id = '<id>';
```

断言：**90 秒内**出现下列之一。两条都算过，因为第一次回收后卡可能已经被重新认领：

- `status = 'pending' AND lease_reclaims >= 1 AND owner IS NULL`，或
- `status = 'running' AND owner <> '<旧 owner>' AND lease_token >= 2`

顺带断言：`lease_reclaims` 不超过 3；超过说明回收循环在打转。

### 9.2 LLM 5 分钟不返回，不该被判 `interrupted`（心跳解耦）

**进程内**：`test_heartbeat_keeps_lease_alive_while_step_hangs`

```python
# 缩小版：lease=2s，stub 的 generate 睡 3*lease（=6s），期间心跳照刷
worker = QuizGenerationWorker(session_factory=db, sets=sets, generation=SlowStub(6.0),
                              lease_seconds=2, poll_interval=0.2)
await sets.create(...); worker_task = asyncio.create_task(worker.start())
await asyncio.sleep(4.5)          # 超过 2 个 lease
row = await fetch_one(...)
assert row["status"] == "running"          # 没有被判 interrupted（这是唯一要的断言）
assert row["lease_expires_at"] > now()      # 租约被续过
await worker.shutdown(); await worker_task
```

这条用例的价值在「改前可红」：把心跳循环停掉（不启动它）再跑同一段，`status` 会在 2 秒后被收敛改成 `interrupted`。

**人工**：把 `_StubGeneration` 的 `generate_quiz_with_verification` 包一层 `await asyncio.sleep(300)`（临时改动，不进提交），跑 5 分钟。断言 `status` 一直是 `running`、`heartbeat_at` 每 15 秒前进一次。

### 9.3 被判 `interrupted` 后，旧持有者的写必须失败

`test_old_holder_writes_are_rejected_after_interrupt`

```python
old_token = await claim(sets, sid)                       # lease_token=1
await execute(db, """UPDATE quiz_sets SET status='interrupted', lease_expires_at=now() - interval '1 second'
                   WHERE id=:id""")                      # 模拟收敛判死
with pytest.raises(LeaseLost):
    await sets.update_fields(sid, lease_token=old_token, generated_count=99)
assert (await fetch_one(... "SELECT generated_count"))["generated_count"] == 0   # 一个字节都没写进去
# 反过来：新持有者（lease_token=2）写同一个字段成功
```

第二条断言是关键：只证明「抛了异常」不够，必须证明**库里没变**。否则条件写可能只是抛了异常但仍然写进去了。

### 9.4 其余八条（含两条回归锁）

| 用例 | 断言 | 性质 |
|---|---|---|
| `test_claim_is_single_winner` | 两个 `claim` 并发 → 一个拿到 `lease_token=1`，另一个 `None`；库里 `lease_token=1`。**同一个测试里再加一条**：两次 `process_quiz_set(sid)` 并发 → stub 的调用次数等于缺额（不是两倍） | 第一条是本次改动；第二条是回归锁 |
| `test_pipeline_crash_is_logged` | stub 的管线抛 `RuntimeError` → `caplog` 里有 `quiz_set_generation_crashed`，且 `_jobs` 里没有残留任务（钉住评审 F1） | 回归锁（现状就有这条日志，重构时别丢） |
| `test_reclaim_limit_marks_interrupted` | `lease_reclaims=2`、上限 3 → `reconcile_once()` 后 `status='interrupted'`、`error_message='上次生成中断'`、`completed_at` 非空 | 本次改动 |
| `test_reconcile_finishes_satisfied_card` | `running` + 3 道题已存在 + `requested=3` + 租约过期 → `completed`、`generated_count=3`；**同一轮里没被回收成 pending**（钉住 §5.1 的顺序） | 本次改动 |
| `test_reconcile_finishes_null_lease_card` | `running` + `lease_expires_at` 为 NULL + 题已够数 → `completed`（钉住评审 A3） | 本次改动 |
| `test_fill_failures_resets_reclaims` | `lease_reclaims=3` + `interrupted` → `fill_failures` 后 `lease_reclaims=0`、`manual_next_visible_at` 非空；随后 `claim` 成功 | 本次改动 |
| `test_shutdown_expires_own_leases` | `worker.shutdown()` 后 `lease_expires_at < now()`、`status` 仍 `running`、`owner` 不变；紧接着 `reconcile_once()` 把它回收 | 本次改动 |
| `test_domain_covers_reclaim_edges` | `(running, pending)` 与 `(running, interrupted)` 都在 `QUIZ_SET_TRANSITIONS` 里 | 本次改动 |

「连点两次只跑一次」就是上表第一行的第二条断言。它**改前就绿**（`_claim` 现在已经是条件 UPDATE），所以它证明不了本次改动，价值只在「别把它改坏了」。原先把它单列成 §9.3 是评审说的伪验收，v2 删掉那节，断言并进 `test_claim_is_single_winner`。

### 9.5 存量测试

- `tests/test_quiz_set_worker.py` 的 5 条（`test_worker_ends_partial_when_some_quizzes_fail` 等）要按 §6.4 传令牌
- `test_poll_scope_covers_pending_and_retryable_failed_only`（`:422`）与 `:210` 用的是 `claimable_ids`。R2 删掉这个方法（§10.2），改写成断言 `claim_next()` 的返回值：`failed` 且额度用完 → `None`；`pending` → 拿到
- `test_resident_poller_claims_pending_sets`（`:304`）与 `test_startup_scan_interrupts_only_stale_running_sets`（`:349`）改到 `start()` / `reconcile_once()` 上

命令：

```powershell
cd E:\code\final-speedrun\backend
.venv\Scripts\python.exe -m pytest -q tests/test_quiz_set_lease.py
.venv\Scripts\python.exe -m pytest -q                       # 基线 318
.venv\Scripts\python.exe -m pytest -q -m integration         # 基线 131
```

（两个基线数字取自 R1 收尾提交 `9ffd428` 的说明。）

---

## 10. 风险与回滚

### 10.1 迁移回滚

019 是纯加法，所以**回滚代码即可，不用回滚迁移**。R2 之前的代码不认识这六列，`SELECT` 只取 `models.py` 里声明的字段，多余的列无害。

真要删（只在确认 R2 数据不需要保留时）：

```sql
ALTER TABLE quiz_sets DROP COLUMN IF EXISTS manual_next_visible_at;
ALTER TABLE quiz_sets DROP COLUMN IF EXISTS next_visible_at;
ALTER TABLE quiz_sets DROP COLUMN IF EXISTS lease_reclaims;
ALTER TABLE quiz_sets DROP COLUMN IF EXISTS lease_expires_at;
ALTER TABLE quiz_sets DROP COLUMN IF EXISTS lease_token;
ALTER TABLE quiz_sets DROP COLUMN IF EXISTS owner;
```

顺序反过来（依赖关系在语法上不存在，但按「后加的列先删」读起来顺）。

一个不对称要写清：**代码回滚后，租约不再被续，也不再被回收**。停在 `running` 的卡又回到「只靠启动扫一次 + 600s 心跳」的老路上，而老代码看的是 `heartbeat_at`，R2 之后这个列不再被写。所以回滚后第一次启动应当把 `running` 的行手工收拾一遍：

```sql
UPDATE quiz_sets SET status='interrupted', completed_at=now(), error_message='上次生成中断'
 WHERE status='running';
```

### 10.2 收敛循环与 `poll_pending_sets`：替换（D10）

| 现有方法 | R2 之后 |
|---|---|
| `poll_pending_sets`（`worker:377-388`） | 删除，形状换成 §5.7 的循环 |
| `claimable_ids`（`quiz_set_service:188-211`） | 删除，换成 `claim_next()`（判据搬进 UPDATE 的 WHERE） |
| `stale_running_ids`（`:213-232`） | 删除，换成 `reclaim_expired()` |
| `recover_stale_sets`（`worker:359-375`） | 方法删除；模块级 `recover_stale_sets()`（`worker:429-431`，`main.py` 与测试在用）保留为 `reconcile_once()` 的薄别名 |
| `start()`（`worker:390-402`） | 重写为 §5.7 |

为什么是替换不是并存：两套派发判据必然漂移。仓库里已经吃过一次这个亏（提交 `4994510` 的标题就是「排序键只有一个钟」）。并存的下场是「启动扫一次」的判据和「每轮收敛」的判据各自演化，最后没人知道哪条生效。

保留一个名字：模块级 `recover_stale_sets()`（`worker:429-431`）改成 `reconcile_once()` 的薄别名。它在 `main.py` 之外的调用方与两个存量测试里被 import，别名让 c5 不必一次改掉所有引用。

### 10.3 风险清单

| 风险 | 严重度 | 处置 |
|---|---|---|
| 事件循环被同步调用冻结超过 60s，本轮心跳漏刷，整批在途卡被判超租约 | **高** | 见 10.4 的前置测量。冻结超过 lease/4 时心跳循环会打 `heartbeat_lag_ms` 警告 |
| 租约从 600s 缩到 60s，对「循环停摆」的敏感度放大 10 倍 | 高 | 同上。这是 R2 唯一的真风险 |
| **app 时钟与 DB 时钟偏差 > lease** | 高 | §1.4 不变式：所有租约时间只在 SQL 里用 `now()`。偏差 > 60s 时，刚认领的卡会被判过期（app 钟快）或死卡永不过期（app 钟慢），两种都静默。c4 的 grep 验收挡这一类 |
| **cap=1 时单卡挂住 → 全局停摆**（C3） | 中 | 某张卡租约有效但管线卡在长单步上（上界 5400s），收敛不派新卡也不回收，其他卡一直等。§5.6 的 `quiz_worker_cap_starved`（连续 3 轮顶满才记）是**处置的信号，不是状态**：看到它就该决定「提 cap」还是「加单题 deadline」，两者都在 §12（第 5、3 条）。R2 不自己拍 |
| **多进程下 A 被暂停 > lease，B 会回收并接手**（C1） | 中 | 这是租约协议的定义行为，不是缺陷。A 恢复后写 `quiz_sets` 会撞令牌：B 接手时 `lease_token` 已经 `+1`，A 手里的是旧值，条件写影响 0 行并抛 `LeaseLost`（§6.1、§6.3）。唯一挡不住的是 `_save_quiz` 的产物行，R3 关掉（§6.5）。不开多进程就没有这一条 |
| 一张卡在 3 次回收内没跑完就被判 `interrupted` | 中 | 用户看到「上次生成中断」并可点「补全」，比永远转圈好。放宽上限改配置即可 |
| 旧持有者与新持有者在同一个进程里重叠运行一个单步的时间 | 低 | 旧的在下一个条件写拿到 0 行后停（§6.3）。产物行的守卫在 R3（§6.5） |
| `_jobs` / `_leased` 在两个协程间共享 | 低 | 只在一次事件循环 step 内读写，无 `await` 间隙，不加锁（§4.7） |
| 心跳循环自己抛异常退出，导致全部租约过期 | 中 | 循环内 `try/except` 继续（§4.1）。测试：让 `renew_leases` 抛一次，断言循环还活着 |
| 多进程部署时并发上限变成 N × 1，且回收不受 `owner` 限制 | 低 | 写进注释。R2 假定单进程；多进程 fencing 是另一件事（§1.2、C1 那一行） |

### 10.4 前置测量（不能跳过）

R2 的第一条提交之前，先量一次：**上传一份 20MB PDF 时，事件循环最长被冻结多久**。

方法：起服务，`loop.call_later(0.1, mark)` 打点（`spec-r1-outside-transaction.md` §5.2 里「检索不阻塞」那条用例用的就是这个手法），同时上传，记最大间隔。

为什么必须先量：`parsers` 的同步解析跑在请求协程里（审计 §2.3 的「事件循环」那一行），这段时间整个事件循环冻结，心跳协程也停。冻结 > 60s 时，R2 会把所有在途出题卡判成超租约并重跑，烧的是真额度。

判定：

- 冻结 < 15s（lease/4）→ 按本单的 60/15/30 落地
- 冻结在 15s 与 30s 之间 → 心跳打得再密也没用，把 `lease` 提到 120s，恢复上界变成 150s，§9.1 的 90 秒断言要一起改
- 冻结 > 30s → 先修那个同步解析（包 `to_thread`），它不是 R2 的活，但 R2 不能建在它上面

---

## 11. 施工顺序（5 个提交，每个一条验收）

按「先加结构，再改行为，最后接循环」的顺序。每个提交单独可回滚、单独可验收。

| # | 提交 | 内容 | 验收（一条） |
|---|---|---|---|
| c1 | `feat(quiz): 套卡加租约列（迁移 019，纯加法）` | `migrations/019_quiz_set_lease.py`（六条 `ADD COLUMN IF NOT EXISTS`，**没有 UPDATE**）；`storage/models.py` 的 `QuizSet` 加六列 + §2.3 那句列注释；`domain.py` 加 `(running, pending)` 迁移边 + §5.4 的「三条写入 SQL 各自守卫」注释；`test_domain_covers_reclaim_edges` | 迁移连跑两次输出「已存在」；`pytest -q` 全绿（此时零行为变化） |
| c2 | `feat(quiz): 认领改成一条条件 SQL，带递增令牌` | `claim_next` / `claim` / `running_count`；`worker._claim` 换成它（顺带消灭 §1.4 的 `worker:156`）；`_track`（摘引用 + `quiz_set_generation_crashed`，F1）；`_pipeline` 的登记/摘牌（A1）；模块级 `_background_jobs` 改成实例的 `_jobs`（A2 的一半）；`fill_failures` 归零 `lease_reclaims`（A4，§6.6）；删 `claimable_ids`；`tests/test_quiz_set_worker.py` 相关用例改到 `claim_next` | `test_claim_is_single_winner`（含连点回归锁）与 `test_fill_failures_resets_reclaims` 绿（§9.4）；**新增一条**：`_pipeline` 抛异常时日志里有 `quiz_set_generation_crashed`（F1 的回归锁） |
| c3 | `feat(quiz): 全局心跳循环，关停置租约过期` | `_heartbeat_loop` + `_heartbeat_once` + `renew_leases` + `lease_states` + `_leased`；删 `worker:220-222`；`expire_leases` + `worker.shutdown()`（只收拾 `_jobs` 一个集合）+ `main.py` 四处改动 | §9.2 绿（stub 睡 3× lease，`status` 仍是 running）；`test_shutdown_expires_own_leases` 绿 |
| c4 | `feat(quiz): 状态与计数写入全部带租约条件` | `_write` 的 `lease_token` 守卫；`update_fields` 返回行数；`finish` 令牌；`LeaseLost` + `worker:235` 与 `:284` 两个分支 + `quiz_set_lease_lost_spend` 日志；`_fail_quietly` 令牌；**§1.4 的软 2 处**（`worker:341`、`quiz_set_service:243` 的 `completed_at` 换 SQL `now()`）；§6.4 的测试改动 | §9.3 绿（判死后旧令牌写不进，库里值不变）；`datetime.now` **不新增**（软 2 处只求「不再新增」，见 §1.4） |
| c5 | `feat(quiz): 收敛循环替换轮询器` | `reconcile_once` 三条语句（收尾与回收用同一个 `COALESCE` 过期判据）；`start()` 重写；`quiz_worker_cap_starved`；删 `poll_pending_sets` / `stale_running_ids` / `recover_stale_sets`（顺带消灭 §1.4 的硬 2 处）；`docs/STATUS.md` 第 31 行与 `services/STATUS` 口径同步 | §9.1 的两条（进程内 + 真进程 `kill -9`）都过；`test_reconcile_finishes_null_lease_card` 绿；**`datetime.now` 在 worker 与 `quiz_set_service` 里 grep 零命中**（硬 3 处已全部消灭）；`pytest -q` 与 `-m integration` 两个基线不掉 |

顺序为什么是 c4 在 c5 之前（而不是先上收敛再看条件写）：收敛一旦开始判 `interrupted`，就会有「卡被判死、旧持有者还在写计数」的真实窗口。条件写先落地，收敛才是安全的。反过来的顺序能让 `kill -9` 的验收更早跑通，但会在中间状态里制造一个 `docs/audit-agent-fallbacks.md` §2.2 那一行描述的「状态撒谎」。

c5 之后不再有独立提交。`docs/STATUS.md` 的口径更新可以并进 c5（它只是一句描述，但必须改，否则文档又开始撒谎）。

---

## 12. 待评审（我拿不准，不自己拍）

1. **`lease_reclaims` 上限 = 3**（§5.3）。理由已按评审 E3 改写（防崩溃循环，不是防烧钱），但「3」这个数没有数据支撑。
2. **退避线性 30/60/90**（§4.2）。为什么不是指数：只跑 3 次的曲线上，线性与指数在 3 分钟量级上没有区别，而线性好算（`lease × n / 2`）。
3. **`step_deadline = 540s` 是否进 R2**（§1.3）。现状单步上界是 5400s（推算）。心跳解耦之后，「活着的进程跑着一步很长的调用」不再是缺陷，但「用户等了 90 分钟」是。补一条单题绝对 deadline 会把 R2 的范围扩到 `_ask_json`，那是 R1 的邻居。**倾向不补**，记成 R3 或 R4 的入口条件。
4. **`failed → pending + 退避`**（方案 §2 L3 第 4 条）。R2 不做：现在的自动重试只有 1 次且立刻跑（`worker:132-148`），给它加退避会把用户看得见的重试推迟几十秒，而「上游 429 立刻重试」这个真问题已经由 R1 的 `call_with_policy` 退避解决了。请裁是否同意。
5. **并发上限默认 1**（§5.6）。R2 保持现状。评审 C3 指出的「单卡挂住 → 全局停摆」就长在这个数上：`quiz_worker_cap_starved` 是**决定点**，看到它就该在「提 cap」与「加单题 deadline（第 3 条）」之间选一个。R2 只让它可见，不自己拍。
6. **`expire_leases` 是否也把 `status` 写成 `interrupted`**（§8.3）。R2 只置租约。若 R4 迟迟不做，用户会看到一张「重启后自动重跑」的卡而不是「上次中断」的卡，行为差异对用户可见。
7. **升级瞬间把「NULL 租约的 running 行」全当过期**（§2.5）。这是评审 A3 选定的那一支，代价是升级后第一轮可能把一批老卡同时收尾或回收。要不要改成「加一次性回填，只让新的 running 行拿到租约」？我倾向不加：回填让迁移有了 UPDATE，而重置的窗口只有一次，且 R1 的查重挡住重复题。

---

## 附录 A：现状锚点（HEAD `9ffd428`，行号已核对）

| 位置 | 内容 |
|---|---|
| `workers/quiz_generation_worker.py:80` | `LEASE_SECONDS = 10 * 60` |
| `:102-117` | 构造参数 `poll_interval` / `lease_seconds` |
| `:124-130` | `process_quiz_set`：认领 → 管线 |
| `:150-173` | `_claim`：`_snapshot` 读 + `transition` |
| `:157` | 认领时写 `started_at` / `heartbeat_at` / `error_message` |
| `:156` | `now = datetime.now(timezone.utc)`（**§1.4 违例**，app 时钟） |
| `:162-164` | `transition(set_id, QUIZ_SET_CLAIMABLE, RUNNING, ...)` |
| `:175-288` | `_run_pipeline` |
| `:219-222` | **每题开始刷心跳（R2 删）** |
| `:235` | `except Exception`（单题失败继续） |
| `:241-246` | `failed_count` 无条件写 |
| `:261-265` | `generated_count` 无条件写 |
| `:273-283` | `finish(...)`，**返回值被丢** |
| `:284-288` | 外层 `except Exception` → `_fail_quietly` |
| `:333-344` | `_fail_quietly`；`:341` 的 `completed_at` 用 app 钟（**§1.4 违例**） |
| `:359-375` | `recover_stale_sets`；`:362` 的 `now` 用 app 钟（**§1.4 违例**） |
| `:377-388` | `poll_pending_sets`，`:384` 串行 `await` 管线 |
| `:390-402` | `start`：扫一次 → 轮询 |
| `:436` | `_background_jobs` 集合 |
| `:439-466` | `schedule_generation`，`:447` 无条件 `create_task` |
| `services/quiz_set_service.py:84-118` | `transition` |
| `:120-122` | `update_fields`，返回 `None` |
| `:124-169` | `_write`；`:157` 的 `WHERE id = :set_id` 是漏洞点 |
| `:188-211` | `claimable_ids` |
| `:213-232` | `stale_running_ids`（看 `COALESCE(heartbeat_at, started_at, created_at)`；`:218` 的 cutoff 用 app 钟，**§1.4 违例**） |
| `:234-244` | `finish`；`:243` 的 `completed_at` 用 app 钟（**§1.4 违例**） |
| `:393-405` | `fill_failures` |
| `domain.py:41-52` | 迁移表（**缺 `(running, pending)`**） |
| `domain.py:56-61` | `QUIZ_SET_CLAIMABLE` |
| `api/quiz_sets.py:214` | 建卡后排期 |
| `api/quiz_sets.py:269-271` | 补全后排期 |
| `main.py:47-63` | 起 worker；`worker` 是 `try` 块局部变量 |
| `main.py:66-69` | 取消 worker 任务 |
| `main.py:71-74` | `drain_background_writes()` → `close_db()` |
| `storage/models.py:332-387` | `QuizSet`；`:381` 是 `heartbeat_at` |
| `services/quiz_generation_service.py:645-693` | `_ask_json`（**无绝对 deadline**） |
| `:1192-1273` | 出题重试循环（3 次 × 生成 + GLM 校验） |
| `:1437-1455` | `_save_quiz` 的按 `(set_id, question)` 查重（R1 新增） |
| `:1457` | `_save_quiz` 的 `session.add(quiz)`，**R2 之后仍无租约条件** |
| `:1433-1465` | `_save_quiz` 短事务（R1 已完成） |
| `llm/chat.py:40` | `CHAT_TIMEOUT = httpx.Timeout(300.0, connect=8.0)` |

## 附录 B：新增常量与配置

```python
# workers/quiz_generation_worker.py
# 租约越短，对时钟一致性的要求越硬：这里所有时间判据都必须在 SQL 里用 now()，
# 不能用 datetime.now() 算好再传（§1.4）。60s 的租约容不下秒级的两套钟。
LEASE_SECONDS = 60            # 唯一的旋钮，其余全部推导
HEARTBEAT_SECONDS = LEASE_SECONDS // 4     # 15
RECONCILE_SECONDS = LEASE_SECONDS // 2     # 30
LEASE_RECLAIM_LIMIT = 3       # 防崩溃循环（不是防烧钱，§5.3）
AUTO_RETRY_LIMIT = 1          # 不变（worker:83）
QUIZ_WORKER_MAX_CONCURRENCY = 1
```

```python
# config.py，接在 quiz_worker_poll_interval_s（:77）之后
quiz_worker_lease_seconds: int = 60
quiz_worker_max_concurrency: int = 1
```

心跳周期与收敛周期**不进配置**（§4.2）。测试通过 `QuizGenerationWorker(lease_seconds=2)` 缩小整组参数。

## 附录 C：一轮收敛的完整日志字段

`reconcile_once()` 返回并打一条日志，评审与排障只看这一行：

```python
logger.info(
    "quiz_worker_reconcile",
    finished=satisfied,          # §5.2 收尾了几张
    reclaimed=reclaimed,         # §5.3 回收了几张
    interrupted=interrupted,     # 其中判死的几张
    dispatched=dispatched,       # §5.6 派发了几张
    running=own_running,         # 本进程当前在途行数（与 cap 一起看停摆，§5.6）
    cap=self.max_concurrency,
    took_ms=elapsed,
)
```

`running == cap` 连续 3 轮时另打一条 `quiz_worker_cap_starved`（§5.6）。它只影响日志，不参与任何判据。
