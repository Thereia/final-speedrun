# R3 施工单 v2：槽位 + 唯一约束 + 计数改推导 + 产物行条件写

> 状态：**待评审**（v2）。2026-11-26。
> v2 相对 v1：并入评审的 5 条必改与 2 条简化，并落实 8 条裁决（处置见 §0）。**v2 可以交实现方**。
> 上游：`docs/archive/plan-task-reliability.md`（§2 I1、§2 L2、§4-B、§5 R3 行、§7 方案乙）。
> 前置：`docs/archive/spec-r2-lease-reconcile.md` **已完成**（提交 `dfe409e`…`135ccb6`）。R2 §6.5 把「产物行的条件写」推给本单，§5.2 把 `generated_count` 改推导推给本单。
> 缺陷：`docs/audit-agent-fallbacks.md` #5。对抗评审：`docs/archive/review-task-reliability.md` §L2 第 1 点、§A。
> 本单只做 R3。不碰 R4 关停、R5 维护脚本、C²、结构切分、出题质量。

---

## 0. 处置表（v2）

15 条全部有落点，**未采纳 0 条**。两条裁决我按「部分采纳」处理并写了理由。

| # | 评审意见 / 裁决 | 处置 | 落在哪 |
|---|---|---|---|
| M1 | `_fail_quietly` 必须走推导，v1 的「不改」是错的 | **采纳**。它写死 `failed`，而 `quiz_set_terminal_status(3,5)` 说那是 `partial`；一张其实有 3 道题的卡落 `failed` 后自动重试从头跑，而「题全写完、死在收尾前」那一窗口会让自动重试算出空位为空、白跑一轮 | §4.4 |
| M2 | 「撞唯一约束视为已完成」要拆成两件事 | **采纳**。撞槽 → `None`（这一位已完成）；丢租约 → 抛 `LeaseLost`（立刻停手）。c2 把两者混成一个 `None` 会直接废掉 R2 的停手语义 | §0.1、§5.5 |
| M3 | 回填的「确定性」是错的；回滚路径是假的 | **采纳**。撤掉「确定」，改为「同刻行的相对位置随机，且不影响任何用户可见顺序」；回滚写成两条带代价的选项，删掉「回滚代码即可」 | §3.3、§8.1、§9.2 |
| M4 | 不变量 SQL 漏了 NULL slot | **采纳**。补一条 `count(q.id) <> count(q.slot)` | §8.2 |
| M5 | c2 单独提交不安全（`finish` 的先读后写依赖 c3 的守卫） | **采纳**。把产物行租约条件提到 c2，`finish` 的推导放 c3 | §11 |
| S1 | 一半篇幅是给评审看的反证，实现方只需六处 | **采纳**。加 §0.2 阅读顺序；论证留在原章节，但不挡实现方 | §0.2 |
| S2 | 行号过度精确，HEAD 一提交就漂 | **采纳**。正文只留函数名 + 行为 + 改成什么；行号只留附录 A 一份 | 附录 A |
| 1 | `failed_count` 语义 + 前端文案 | **部分采纳**：**「缺额」与「失败」分开**——缺额由 `error_message` 说清，`failed_count` 只数失败。v1 把缺额塞进 `failed_count` 是错的 | §4.2 |
| 2 | 详情页按 `slot` 排序 | **不同意**：保持 `created_at, id` | §2.3 |
| 3 | `slot` 必填 | **采纳**：无默认值，漏传抛 `ValueError` | §5.3 |
| 4 | 插入时 `FOR SHARE` | **不同意**：不加锁，接受那个瞬间窗口（行数上界仍成立） | §5.4、§9.1 |
| 5 | `_WRITABLE_FIELDS` 删 `requested_count` | **采纳** | §4.3、§11 c4 |
| 6 | `failed_count` 终态刷缓存 | **部分采纳**：原则同意（终态把缓存刷成真值），但裁决 1 之后 `failed_count` 不是派生值，没有「真值」可刷。能刷的只有 `generated_count`，它在终态刷新 | §4.8 |
| 7 | README 补 016/018/019 | **采纳**，独立一行，不混进 c1 的 diff | §11 c5、附录 C |
| 8 | `_fail_quietly` 走推导 | **改为必须**，见 M1 | §4.4 |

### 0.1 一句话

把「这套还缺哪几个位置」从**一个会被写错的列**（`generated_count`）换成**一个不会重的位置**（`quizzes.slot` + `UNIQUE(set_id, slot)`），并让产物行的插入也带上「我还持有这张卡的租约」这个条件。于是重试、补缺额、连点、杀进程都收敛到同一终态，且不会多出题。

产物行写入只有三种结局，**三者不许合并**：

| 结局 | 返回 | 谁触发 | 为什么不能合并 |
|---|---|---|---|
| 插进去了 | `dict` | 正常一次 | — |
| **撞槽**（这一位已被占） | `None`，视为这一位已完成 | `(set_id, slot)` 唯一索引 | 它是**预期结果**，不是错误；抛出去会被 done 回调记成「崩溃」 |
| **丢租约**（这卡不归我了） | 抛 `LeaseLost`，立刻停手 | 插入的 `WHERE lease_token / lease_expires_at` | 吞成 `None` 会让管线继续为别人出题，R2 §6.3 的停手语义当场作废 |

（`LeaseLost` 与「同题重复」返回到既有行也是三件不同的事，见 §5.5。）

### 0.2 实现方只读这六处

1. §0 本表 + §0.1 的三种结局
2. §2.2 的空位 SQL
3. §5.1 的插入 SQL 与 §5.2 的三分支
4. §7.1 的四步迁移
5. §8.1 的用例表
6. 附录 C 的机械改动清单

其余章节是论证，改代码时不必读；附录 A 是唯一带行号的地方。

---

## 1. 边界

### 1.1 解决什么

| 缺陷 | 机制（改前） | R3 的处置 |
|---|---|---|
| 审计 #5：题目行与计数分两个事务，崩溃窗口内重试**多出一道题** | 题目行 commit 在 `_save_quiz` 里，`generated_count` 在另一个事务里由 worker 写；重跑时 `missing = requested - generated_count` 用的是可能陈旧的列 | 缺额由**空槽位**算（§2），`generated_count` 与终态由 `COUNT(quizzes)` 算（§4），「题已写、计数未写」在语义上不存在 |
| 评审 §A / R2 §6.5：产物行是裸 `INSERT`，旧持有者能写脏题行 | `_save_quiz` 无条件 `session.add(quiz)` | `INSERT … SELECT … WHERE 仍持有有效租约`；**撞槽**返回 `None` 视为完成，**丢租约**抛 `LeaseLost`（§5） |

### 1.2 不做

`chunks(file_id, chunk_index)` 唯一约束（属于结构切分那条线）、R4 优雅关停、出题质量、C²、前端文案与排序（§2.3、§3.5）。

### 1.3 直接依赖 R2 的部分

认领是一条条件 SQL 且令牌在 SQL 里 `+1`（R3 的守卫需要「我是哪一次认领」）；每次计数/终态写都带 `lease_token`；收敛先收尾后回收且收尾判据已经是 `count(*)`；`_save_quiz` 自己开短事务。

---

## 2. 槽位是什么

### 2.1 定义

`quizzes.slot` 是这道题在套卡里的**逻辑位置**，取值 `0 … requested_count-1`。

它是「第几题」，不是「第几个被插入的」。位置 2 可以先于位置 1 落库（第 1 题失败、第 2 题成功是常态），也不是 `created_at` 顺序（克隆套卡的 5 行 `created_at` 完全相同），更不是 id 顺序（`uuid4` 随机）。

老数据的回填值可能越界，那是 §3.3 写明的例外；新写入永远在范围内。

### 2.2 空位 SQL（实现方读这一段）

```sql
SELECT gs AS slot
  FROM quiz_sets s
  CROSS JOIN LATERAL generate_series(0, s.requested_count - 1) AS gs
 WHERE s.id = :set_id
   AND NOT EXISTS (
         SELECT 1 FROM quizzes q WHERE q.set_id = s.id AND q.slot = gs
       )
 ORDER BY gs
```

四个细节：

1. **上界取自 `quiz_sets.requested_count`，不从 Python 传。** 传进来的值来自认领那一刻的 `RETURNING`，多一条能漂的路。
2. **`NOT EXISTS` 走 `ux_quizzes_set_slot` 唯一索引**，不新建索引：空位查询与唯一约束是同一件事的两个方向。
3. **返回列表而不是计数。** 调用方要用它做「第 j 个空位 ↔ 计划第 j 项」的绑定，也要用它落日志（`第 3/5 位`）。
4. **返回空列表有两种可能**：位置全满，或套卡被删。不必区分——全满时 `finish` 收尾，卡被删时 `finish` 影响 0 行并记 `quiz_set_finish_rejected`。

### 2.3 与出题计划、显示顺序的关系

出题计划仍然是内存里的列表（方案 §7 方案乙：不建 `quiz_slots` 表，「位置有没有被填」已由唯一约束唯一决定）。绑定规则：**当次认领内，空位列表第 j 个 ↔ 计划第 j 项**。计划由 `_plan_quiz_sources` 按 `_point_usage` 现算，而 `_point_usage` 读库，所以「一题一点、同点最多 2 题」在跨次重试上仍然成立。

代价：**同一个 slot 在不同次认领里可能考不同的知识点**。槽位是位置，不是身份。

显示顺序：`detail()` 仍是 `ORDER BY created_at, id`。**已裁决：不按 `slot` 排**（评审不同意）。理由是这样回填出来的、猜出来的位置永远不会变成用户看得见的东西。

### 2.4 为什么不是别的算法

`requested=3`、位置 1 失败、0 与 2 成功（库里 `slot` = {0,2}）：

- 空位 SQL 返回 `[1]`，本次只补一道，落在位置 1。
- 按 `COUNT(*)` 顺延（改前的形状）：`missing = 3-2 = 1`，写第 3 个位置（`slot=2`）→ 撞唯一索引。
- 按 `MAX(slot)+1`：中间的空位永远填不上，还会越过 `requested-1` 继续长，行数没有上界。
- 每次现算 `row_number() OVER (ORDER BY created_at)`：等于每次重新解释历史，位置必须在写入那一刻定死。

---

## 3. 唯一约束与老数据

### 3.1 约束

```sql
CREATE UNIQUE INDEX IF NOT EXISTS ux_quizzes_set_slot ON quizzes (set_id, slot);
```

- 用**唯一索引**而不是 `ADD CONSTRAINT`：`IF NOT EXISTS` 让它天然可重复执行（`ADD CONSTRAINT` 没这个子句，要写 `DO` 块查 `pg_constraint`）。
- `models.py` 写成同名的 `Index("ux_quizzes_set_slot", "set_id", "slot", unique=True)`：旧库跑迁移、新库 `create_all` 两条路径得到**同一个索引名**。
- 附带 `CHECK (slot IS NULL OR slot >= 0)`。**为什么不是 `slot < requested_count`**：`CHECK` 不能引用别的表，上界由 §2.2 的 `generate_series` 保证。

### 3.2 允许 NULL

`slot` 可空，三条理由：回滚到 R2 代码后旧 `_save_quiz` 会插不带 `slot` 的行（列 NOT NULL 会让回滚期间出题全挂）；NULL 不参与唯一性（`NULLS DISTINCT`），多条 NULL 不互相冲突；迁移是「先加列、后回填」，中间那一瞬间必须有 NULL 的空间。

代价：NULL 是真实的第三态。§8.2 的不变量 SQL 会把它抓出来，§9.2 写了它出现时怎么办。

### 3.3 回填（撤掉 v1 的「确定性」）

**决定：回填。** 现有 24 行全部拿到一个位置。

为什么不是「留 NULL，读到 NULL 就当空位」：

- 「这套还缺几道」会出现**两套算法**（有位置的按位置算，NULL 按行数算），两套必然漂移，而 I1 的全部价值就是只有一个口径。
- 具体坏结果：一张老 `partial` 卡（3 行、`requested=5`、位置全 NULL）被点「补全」时，空位 SQL 认为 0…4 全空 → 补 5 道 → 库里变成 8 行。这正是 R3 要杀的缺陷换个入口。
- 为什么不是「留 NULL，但空位 SQL 里把 NULL 行也当占位」：那要把回填逻辑搬进每次查询，`SELECT` 里带 `row_number` 且与写侧一致——比一次性回填贵得多，也更容易错。

回填 SQL（幂等）：

```sql
WITH targets AS (
  SELECT q.id,
         (SELECT COALESCE(max(slot), -1) FROM quizzes WHERE set_id = q.set_id) AS base,
         row_number() OVER (PARTITION BY q.set_id ORDER BY q.created_at, q.id) AS rn
    FROM quizzes q
   WHERE q.slot IS NULL
)
UPDATE quizzes q
   SET slot = t.base + t.rn
  FROM targets t
 WHERE q.id = t.id
   AND q.slot IS NULL;
```

- 第二次执行：`targets` 为空 → 0 行。
- 全是 NULL 的套卡：`base = -1` → `0 … n-1`。
- 半有半无的套卡：新行排在 `max(slot)` 之后，不与已有位置撞。
- 为什么用 `max(slot)+1` 起步而不是「整套重排」：整套重排会改动已经有位置的行，与「写入那一刻定死」冲突，也没法幂等。

**「同刻两行谁先」是随机的，v1 说「确定」是错的。** `ORDER BY created_at, id` 里 `id` 是 `uuid4`，两行 `created_at` 完全相同时（克隆套卡的 5 行就是），谁拿 0 谁拿 1 由随机 uuid 决定。这只影响**位置编号本身**，不影响任何用户可见顺序：详情页仍按 `created_at, id` 排，卡片数字由 `COUNT` 得。回填幂等性来自 `WHERE slot IS NULL`，不来自排序稳定。

**越界要写清**：如果某套卡行数大于 `requested_count`（老缺陷遗留），回填会给出 `>= requested_count` 的位置。后果是「不计入任何空位、但计入 `COUNT`」，卡片按 `n >= requested` 收尾。实测当前库里 0 套这种数据，迁移会把这类套卡打印出来当告警（§7.2）。

### 3.4 不加「同题重复」的唯一约束

库里已有 2 组同套同题干的行（R1 那条 `(set_id, question)` 查重在并发下漏掉的结果）。加 `UNIQUE(set_id, question)` 会让它们变成硬错误，并把「两道表述相同但都合法」变成不可能。内容查重保持软，R3 不动它，只把它与「撞槽」的区别写清（§5.5）。

### 3.5 不暴露 `slot`

`QuizSetQuizItem` 不加字段：暴露它就把内部位置变成前端要维护的契约，而老数据的位置是猜的。前端契约一行不改。

---

## 4. 计数改推导

### 4.1 派生的是哪两个

```python
generated = COUNT(quizzes WHERE set_id = :id)                    # 一直是真话
status    = domain.quiz_set_terminal_status(generated, requested) # 已有函数，不改
```

**能推导的只有这两样。** `failed_count` 不是派生的，见 §4.2。

### 4.2 `failed_count` 保持「这一次跑失败了几道」（裁决 1）

裁决原话：「缺额」和「失败」要分开——前者由 `error_message` 说清，后者才进 `failed_count`。所以：

- `failed_count` 仍是一列，仍由管线在**单题失败时 +1**（带令牌的条件写，R2 已经这样了）。
- 它**不是**「还差几道」。缺额由卡片上的 `已生成 x/y` 与 `error_message` 表达。
- 修掉「跨认领累积」：**认领时 `failed_count = 0`**（`claim` / `claim_next` 各加一行）。改前一张 5 道的卡重试两轮各失败 2 次会显示「4 道失败」，改后只反映最近一次跑。

为什么不是「把缺额塞进 `failed_count`」（v1 的做法）：`requested - generated` 在「知识点不够只出 3/5」时是 2，但那 2 位不是失败，`error_message` 说的是「课件里只提炼出 3 个可出题的知识点」。用同一个数表达两件事，必然在其中一个场景上撒谎。

为什么不是「干脆删掉这一列」：失败是**事件**，不落产物行，无法从 `quizzes` 推出来（I1 管的是「能推导的状态」，这不属于）。

### 4.3 改动清单（函数 → 行为 → 改成什么）

行号见附录 A。

| 函数 / 位置 | 现在什么行为 | R3 改成什么 |
|---|---|---|
| `quiz_set_service._summary` | 从行上读 `generated_count` / `failed_count` | 多一个 `generated` 入参（调用方给 COUNT）；`failed_count` 仍读列（§4.2） |
| `list_for_notebook` | 两条查询（笔记本 + 套卡），计数读列 | 再加一条 `GROUP BY`（§4.5），不许逐套 `count(*)` |
| `detail` | 计数读列 | `len(quizzes)`（整套题已经捞出来了，零额外查询） |
| `snapshot` | `_summary(row)` | 单套一次计数（`_counts([id])`） |
| `create` | `_summary(row)` | `generated=0` |
| `rename`、`fill_failures` | `_summary(row)` | 各一次 `_counts([id])`（同一份结果复用） |
| `duplicate` | 复制题目行，不写 `slot` | 复制时写 `slot=原行.slot`；否则克隆是一套「全是空位」的卡 |
| `finish` | 用调用方传的 `generated_count` / `requested_count` | 自己读 `requested_count` + `COUNT`，用 `quiz_set_terminal_status` 定状态（§4.6） |
| `finish_satisfied` | 已按 `COUNT` 判，并写 `generated_count = s.n` | 保留；把「R3 之前判据过宽」的注释改成「R3 之后行数有上界，`n >= requested` 与 `n == requested` 等价」 |
| `reclaim_expired` | 不动计数 | 顺手刷新 `generated_count`（判 `interrupted` 也是终态，§4.8） |
| `claim` / `claim_next` | 不清 `failed_count` | 加 `failed_count = 0`（§4.2） |
| `_claim_row` + 两条认领 SQL 的 `RETURNING` | 带回 `requested_count` / `generated_count` 供日志 | 只回 `id, lease_token`；删 `quiz_set_claimed` 的 `generated=` 字段 |
| `worker._run_pipeline` | `generated = snapshot["generated_count"]`；`missing = requested - generated` | 改成 `slots = await self._sets.free_slots(set_id)`，循环 `for slot in slots` |
| `worker._run_pipeline`（单题成功分支） | 每题写 `generated_count` | **整段删**。题行落库就是进度 |
| `worker._run_pipeline`（单题失败分支） | 写 `failed_count` + `error_message` | 保留（§4.2）；本地 `failed` 从 0 起（认领已归零），撞槽跳过**不计**失败 |
| `worker._run_pipeline`（收尾） | `finish(set_id, generated_count=…, requested_count=…, …)` | `finish(set_id, lease_token=token, error_message=…)` |
| `worker._claim_auto_retry` | 日志里的 `missing` 从列算 | 用空位数 |
| `api/quizzes.py` 旧 job-progress | `failed` 取 `data["failed_count"]` | 值不变；语义仍「失败次数」，加一句注释说明缺额看 `generated/requested` |
| `_WRITABLE_FIELDS` | 含 `requested_count` | 删掉（裁决 5）：R3 之后「位置 0…requested-1」是硬不变量，删掉那个入口，而不是加注释 |
| `update_fields` | 生产路径两处调用（两个计数） | 只剩单题失败那一处；它继续保留（§4.7） |

### 4.4 `_fail_quietly` 也走推导（必改 1）

改法：把 `transition(..., QUIZ_SET_FAILED, ...)` 换成先用 `quiz_set_terminal_status(COUNT, requested)` 定状态，再走同一个带令牌的条件写。

为什么必须改（评审的两条后果，比我 v1 的理由强）：

1. 一张「其实有 3 道题」的卡落 `failed`，而 `_claim_auto_retry` 只认 `failed` → 自动重试从头跑，空位却只有 2 个，白烧一轮。
2. 更糟：`_fail_quietly` 是管线异常的唯一兜底路径，而「题全写完、死在收尾前」正是 audit #5 那个窗口。这时 `COUNT = requested`，卡却落 `failed`，自动重试进来算出空位为空 → 白跑一轮，而 `finish_satisfied` 又因为 `status <> 'running'` 救不回来。

改完之后：有产物落 `partial`（诚实），0 产物落 `failed`（保留自动重试一次）。`_claim_auto_retry` 一行不用动。

### 4.5 列表页只发一条 `GROUP BY`

```python
rows = await session.execute(
    select(Quiz.set_id, func.count())
    .where(Quiz.set_id.in_([row.id for row in sets]))
    .group_by(Quiz.set_id)
)
counts = {row[0]: row[1] for row in rows}
```

一次查询走 `idx_quizzes_set`。为什么不是每套一次 `count(*)`：那是 N+1（评审 §B 已裁定「一条 GROUP BY 同时拿到一致与不 N+1」）。为什么不是物化视图或缓存列：方案 §4-B，「对账」比派生复杂，而 R3 的目标正好是删掉账。`sets` 为空时直接跳过。

### 4.6 `finish` 一次读 + 一次条件写（不新增第五条状态写入 SQL）

```python
async with self._session() as session:
    row = (await session.execute(text("""
        SELECT requested_count,
               (SELECT count(*) FROM quizzes q WHERE q.set_id = s.id) AS generated
          FROM quiz_sets s WHERE s.id = :set_id
    """), {"set_id": sid})).mappings().first()
    if row is None:
        return False                       # 卡被删了，与「条件没命中」同义
    generated, requested = int(row["generated"]), int(row["requested_count"])
    changed = await self._write(
        set_id,
        {"generated_count": generated, "error_message": error_message,
         "completed_at": SQL_NOW},
        status=quiz_set_terminal_status(generated, requested),
        allowed_from=(QUIZ_SET_RUNNING,), lease_token=lease_token, session=session,
    )
    await session.commit()
return bool(changed)
```

三个决定：

1. **一次读 + 一次条件写，同一个事务。** `_write` 已支持传 `session`，不需要新方法。
2. **不把三态判定搬进 SQL 的 `CASE`。** `domain.quiz_set_terminal_status` 是这份规则唯一的定义；搬进 SQL 就有两份，必然漂移。收敛那边之所以在 SQL 里写，是因为它要一条语句原子处理一批卡；`finish` 只处理一张。所以 `quiz_sets` 仍然只有四条状态写入 SQL，`STATUS.md` 那句不用改。
3. **读与写之间计数不会变，而这依赖本单自己的产物行守卫。** 此刻的持有者是我，而唯一能给这套卡插题目的路径是 `_save_quiz`，它的 `WHERE` 要求令牌等于当前值。别的令牌插不进来。**这条依赖要写进 `finish` 的注释**：谁删掉产物行的租约条件，`finish` 的推导同时失效。也正因为这条依赖，产物行守卫必须在 `finish` 之前提交（§11 的 c2 在 c3 前）。

### 4.7 `update_fields` 只剩一个生产调用方

R3 删掉 `generated_count` 那一笔之后，生产路径上只剩单题失败那一处（`failed_count` + `error_message`，带令牌），其余调用方是测试。

**保留**。它是「改非状态字段」的唯一一道门，删掉等于把 `_write`（接受任意字段名）暴露出去，而白名单与 `LeaseLost` 的抛法都挂在它身上。测试里对它的两条断言（条件写挡得住旧令牌、新令牌写得进）继续覆盖 `_write` 的令牌守卫。

后果：R3 之后**生产路径上会出现 `LeaseLost` 的地方有两个**——`_save_quiz`（插入被租约条件挡住）与这一处失败计数写（写不进说明卡已经不归我）。worker 那条 `except LeaseLost: raise` 因此有两条触发路径，语义不变（§5.3）。

### 4.8 `generated_count` 列留作缓存，终态刷新

`finish`（§4.6）、`finish_satisfied`、`reclaim_expired`（判 `interrupted` 也是终态）三处把它刷成 `COUNT(*)`。

**为什么刷**：I1 管的是「读路径不许信列」。列留在库里就一定有人直接 `SELECT` 它。让它在终态与推导一致，成本是三条 SQL 里各一行。
**为什么不删列**：迁移 020 约定「可重复执行」，`DROP COLUMN` 不满足，还会破坏 R2 的回滚故事（回滚代码即可，不动迁移）。
**为什么不在 `pending` / `running` 时刷**：没有读路径看它，多一次写就多一个「状态撒谎」的窗口。
**`failed_count` 不在其中**：裁决 1 之后它不是派生值，没有真值可刷（裁决 6 的处置）。

---

## 5. 产物行条件写

### 5.1 插入 SQL（实现方读这一段）

签名：`_save_quiz(*, set_id, slot: int, lease_token: int, difficulty, question, correct_answer, options, evidence=None, knowledge_point=None) -> dict | None`。

```sql
INSERT INTO quizzes (
    id, set_id, slot, question, correct_answer, options, difficulty,
    created_at, updated_at, source_chunk_ids, source_pages,
    source_file_id, knowledge_point_id
)
SELECT :id, :set_id, :slot, :question, :correct_answer,
       CAST(:options AS jsonb), :difficulty,
       :created_at, :updated_at,
       CAST(:source_chunk_ids AS jsonb), CAST(:source_pages AS jsonb),
       :source_file_id, :knowledge_point_id
  FROM quiz_sets s
 WHERE s.id = :set_id
   AND s.status = 'running'
   AND s.lease_token = :lease_token
   AND s.lease_expires_at > now()
ON CONFLICT (set_id, slot) DO NOTHING
RETURNING id, slot
```

六个决定：

1. **租约条件写在 `WHERE` 里，与插入同一条语句。** 分两步（先查租约再插）就是先查后改，R2 §3.3 已否。
2. **`ON CONFLICT (set_id, slot) DO NOTHING` 而不是 `try/except IntegrityError`。** 撞约束不污染 session；「位置已被占」是预期结果，不该走异常通道。**为什么不是 `DO UPDATE`**：那会把别人已经写好的题覆盖掉。
3. **`lease_expires_at > now()` 不写 `COALESCE`。** NULL 与任何值比较都不成立，「没有租约就没有持有者」，正是想要的语义。
4. **`created_at` / `updated_at` 仍从 Python 传。** 它们不参与任何租约判据（R2 §1.4 把「时间进 SQL」限定在租约列与收尾时间）。
5. **它不锁 `quiz_sets`**：`FROM quiz_sets s` 是普通 SELECT 读快照，不取行锁，不跟认领、心跳抢。
6. **JSONB 三列必须 `CAST(... AS jsonb)` + 先 `json.dumps`。** 走 ORM 时类型系统代劳，裸 SQL 没人代劳。仓库已有这个模式的注释（`chat_service._json`）。**这是本单最容易在运行期才炸的一处**，而它炸在写题行上，会被 worker 当成「这一题生成失败」。

### 5.2 插入 0 行时怎么分辨

```sql
SELECT s.status,
       s.lease_token,
       s.lease_expires_at > now() AS lease_alive,
       EXISTS (SELECT 1 FROM quizzes q WHERE q.set_id = s.id AND q.slot = :slot) AS slot_taken
  FROM quiz_sets s
 WHERE s.id = :set_id
```

按顺序判：

| 结果 | 处置 |
|---|---|
| 没有行 | 抛 `NotFoundException("试题集不存在")`（`_save_quiz` 改前就有这条路径） |
| `lease_alive` 假 / `status <> 'running'` / `lease_token` 不等 | **抛 `LeaseLost`** |
| `slot_taken` 真（而租约还有效） | 返回 `None`，记 `quiz_slot_already_filled`（warning） |
| 其它 | 记 `quiz_save_unexplained`（error）并抛 `LeaseLost`（防御分支） |

**顺序不能换**：两者同时成立时（租约已丢 + 位置已占），正确答案是 `LeaseLost`——卡不归我了，不该因为「位置被占」而假装完成。

**`LeaseLost` 要在 `async with self._session()` 之外抛**：`get_session` 的异常路径会打一条 `database_session_error` 的 ERROR，而租约丢失是正常竞态（R2 §6.3），不该伪装成数据库故障。

### 5.3 `LeaseLost` 必须穿过出题服务的重试循环

`generate_quiz_with_verification` 用 `except NotFoundException: raise` + `except Exception:`（重试 3 次）接住一切，必须在旁边加：

```python
except LeaseLost:
    raise
```

不加会怎样：租约丢失被当成「这一题生成失败」，重试 3 次（3 次 LLM + 3 次 GLM 全烧），最后抛 `ValidationError`，worker 那条 `except LeaseLost: raise` 永远收不到，与 R2 §6.3 的「立刻停、不重试」直接矛盾。

参数（裁决 3）：`slot: int` 与 `lease_token: int` **必填、无默认值**，漏传抛 `ValueError`。理由：默认 `None` 会变成「静默留一个空位」，那是数据缺陷而不是报错；必填让漏传在第一次跑就炸。代价是几个直接调这个方法的测试要补参数（附录 C）。

### 5.4 两道闸，各管一件事（不加锁，裁决 4）

| 闸 | 管什么 | 挡不住什么 |
|---|---|---|
| `WHERE … lease_token, lease_expires_at > now()` | 我**现在**还有没有资格给这张卡写产物 | 快照读到租约有效、语句执行期间租约刚好过期的那一瞬间 |
| `UNIQUE(set_id, slot)` | 一个位置只有一道题 | 同一时间两个不同位置各写一道（合法） |

第二道闸给的是**行数上界**：每个位置最多一行，位置只有 `0…requested-1`，所以 `COUNT(quizzes) <= requested_count` 永远成立。改前那张「requested=5 却有 6 道题」的卡在这个结构下不可能出现，**包括那个瞬间窗口**：窗口里写进来的行占的是一个唯一位置，挤掉的是下一次重试的一道题，而不是让行数越界。

裁决 4 已定：**不加 `FOR SHARE`**。代价是上面那一行「挡不住」的内容，收益是不让回收路径与插入互相等锁。

### 5.5 同题重复 / 撞槽 / 丢租约（三件不同的事）

| | 同题重复 | 撞槽 | 丢租约 |
|---|---|---|---|
| 判据 | `(set_id, question)` 命中既有行（R1 加的软查重） | `(set_id, slot)` 命中既有行 | 插入的 `WHERE` 里令牌或过期条件不成立 |
| 含义 | 这道题的**内容**库里有了 | 这个**位置**被别人占了 | 这张卡不归我了 |
| 返回 | 既有行（`dict`） | `None` | 抛 `LeaseLost` |
| 日志 | `quiz_duplicate_skipped`（info） | `quiz_slot_already_filled`（warning） | `quiz_set_lease_lost_spend`（warning） |
| 后果 | `COUNT` 不变，继续下一题 | `COUNT` 不变，继续下一题 | 整批立刻停，不写终态、不继续 |
| 现实频率 | 并发排期 / LLM 无视 `avoid_questions` | 只有两个持有者同时写同一位置才会（防御） | 罕见竞态 |

**为什么前两者不许抛**：一次正常的重试如果抛出去，`_track` 的 done 回调会把它记成 `quiz_set_generation_crashed`（ERROR），把「重复」伪装成「崩溃」，日志立刻失去信用。R2 §3.4 对「认领 0 行」已经立了同样的规矩。

**为什么撞槽用 `None` 而不是新异常**：worker 每题有三种结局（成功 / 失败 / 位置已被占），而「位置已被占」既不是错误也不是失败。`None` 只多两行（`if quiz is None: continue`），而 `(quiz or {}).get("question")` 本来就容忍 `None`。

**为什么不给「丢租约」也返 `None`**：那会让管线在丢了租约之后继续为别人出题、继续烧额度，而 R2 全部条件写的价值就是「丢租约立刻停」。

---

## 6. 补缺额、自动重试、回收：在槽位上有什么区别

四条路径都走同一个 `_run_pipeline`，而它每次都从库里重算空位，所以槽位不跨认领保留状态。区别只在「进来时空位是哪些」。

| 路径 | 认领前态 | 进来时空位 | `lease_reclaims` | `auto_retries_used` |
|---|---|---|---|---|
| 用户「补全」/「重试」 | `partial` / `failed` / `interrupted` | 缺的那几个 | 归零（R2 §6.6） | 不动 |
| 自动重试（同一任务内立刻重跑） | 只 `failed` | 通常全部（`failed` 多半意味着 `COUNT=0`），但不总是 | 不动 | +1 |
| 收敛回收 → 派发 | `running`（租约过期）→ `pending` 带退避 | 缺的那几个 | +1（到 3 判 `interrupted`） | 不动 |
| 收尾 | `running`（租约过期） | 不派发 | 不动 | 不动 |

四条结论：

1. **「从头再来」与「补洞」的分界不是路径，是空位集合。** 自动重试通常是「全空」，但一张被 `_fail_quietly` 判过的卡可能已经有产物——§4.4 改完之后那种卡落 `partial`、不进自动重试，所以「自动重试 = 全空」在 R3 之后基本成立。验收里「只补缺额」仍打在**用户补全**与**回收后派发**上。
2. **回收把有 3/5 行的卡放回 `pending`，于是自动派发成了「系统级补洞」路径。** 这是 R2 引入 `running → pending` 之后才有的路径（改前的自动重试只发生在 `failed` 上）。R3 之后它天然正确。
3. **`lease_reclaims` 与槽位正交。** 回收不动 `quizzes`，回收 3 次不改变空位集合；用户补全把 `lease_reclaims` 归零是「别在第 0 圈又被判死」，与位置无关。
4. **计划每次都重算**，所以同一个位置在不同次认领里可能考不同知识点；跨次稳定的是「一题一点、同点最多 2 题」（由 `_point_usage` 读库保证）。

**为什么不用「把计划落库、让 slot 与知识点固定绑定」**：方案 §7 方案乙。`quiz_set_knowledge_points` 已经编码了「有哪些点、每点最多几题」，再存一张 `quiz_slots` 就是给「位置填没填」存第二份真相。

---

## 7. 迁移 020

文件 `backend/migrations/020_quiz_slot.py`，结构照抄 `019_quiz_set_lease.py`（`ALTER_STATEMENTS` / `INDEX_STATEMENTS` / `MigrationReport` / `apply`）。

### 7.1 四步（顺序不能换）

1. `ALTER TABLE quizzes ADD COLUMN IF NOT EXISTS slot integer`
2. **回填**（§3.3 的 `WITH targets … UPDATE`；回报受影响行数）
3. `CREATE UNIQUE INDEX IF NOT EXISTS ux_quizzes_set_slot ON quizzes (set_id, slot)` —— 放在回填之后：回填一旦给出重复位置，建索引当场报错，比事后排查便宜
4. `DO` 块查 `pg_constraint` 后 `ADD CONSTRAINT quizzes_slot_non_negative CHECK (slot IS NULL OR slot >= 0)`

**与「纯加法」的偏差要当面说清**：第 2 步是一条 `UPDATE`，所以本迁移不是 100% 纯加法，只有 1 / 3 / 4 是。

- 收益在 §3.3：留 NULL 等于让「还缺几道」有第二套算法，而老 `partial` 卡在这期间被点「补全」就会多出一倍的题。
- **为什么不是「先纯加法上线，回填留给 R5 维护脚本」**：那在两次发布之间开一个窗口，窗口里所有老卡的空位都是错的——正是 R3 要关掉的缺陷换个入口。
- 回填只写 `slot` 一列、只写一次、可重复执行，失败整个事务回滚。数据量 24 行。

### 7.2 报告

`MigrationReport`：`executed`、`column_added`、`backfilled`（重复执行 0）、`index_created`、`constraint_added`、`out_of_range`（回填后 `slot >= requested_count` 的套卡 id，实测应为空）。

### 7.3 前置只读检查

```sql
-- 1) 行数 > requested_count 的套卡（回填会越界）
SELECT s.id, s.title, s.requested_count, count(q.id) AS rows
  FROM quiz_sets s JOIN quizzes q ON q.set_id = s.id
 GROUP BY s.id, s.title, s.requested_count
HAVING count(q.id) > s.requested_count;

-- 2) 已经有位置的行（迁移前应为 0 行；非 0 说明这个库跑过一次 020）
SELECT set_id, count(*) FROM quizzes WHERE slot IS NOT NULL GROUP BY set_id;
```

实测 2026-11-26：查询 1 返回 0 行，查询 2 不适用（列还不存在）。

### 7.4 幂等与部署顺序

- 重复执行：加列 no-op；回填 `targets` 为空 → 0 行；索引 `IF NOT EXISTS` → no-op；`CHECK` 由 `pg_constraint` 挡住。
- **先跑 020，再起新代码。** 反过来 `_save_quiz` 的新 INSERT 直接 `UndefinedColumn`，所有出题失败。`create_all` 只补表不补列。
- 测试库就是共享库（`conftest` 用 `get_settings().database_url`），**跑 `-m integration` 之前必须先把 020 应用到那个库**。R1/R2 同样踩过。

---

## 8. 验收

### 8.1 用例

「改前红」= 今天就能写在现有代码上、今天就失败的用例。**四条够格**，其余是新增行为的钉子或回归锁，不包装成验收。

| # | 用例 | 断言 | 性质 |
|---|---|---|---|
| 1 | 陈旧计数不加题 | `requested=2`、2 行已有、`generated_count=1`（模拟「题已写、计数未写」的崩溃窗口）→ 跑完 `COUNT=2` 且替身**一次都没被调用** | **改前红**（今天 `missing=1`，会多出一道） |
| 2 | 终态由行数定 | `requested=3`、3 行已有 → `finish` 之后 `status=completed` | **改前红**（今天由调用方传的计数决定） |
| 3 | 崩溃兜底也走推导 | `requested=3`、2 行已有 → 让资料准备抛异常触发 `_fail_quietly` → `status=partial`，且没有发生第二次管线（自动重试不触发） | **改前红**（今天落 `failed`，且自动重试会再跑一轮） |
| 4 | `failed_count` 不跨认领累积 | 造 `failed` 卡、`failed_count=4` → 认领一次 → `failed_count=0` | **改前红**（今天不清零） |
| 5 | 位置是逻辑位置 | `requested=3`，预置 `slot=0` 与 `slot=2` → 跑完位置集合 `{0,1,2}`、`COUNT=3`、`status=completed` | 新行为。它同时钉住「按 `COUNT` 顺延」那个错实现（那样会撞 `slot=2` 而不补位置 1，卡片落 `partial`） |
| 6 | 旧令牌写不进产物行 | 认领拿令牌 1 → 卡改 `interrupted` → 用旧令牌调 `_save_quiz` 抛 `LeaseLost`，且 `COUNT` 一个字节没变 | 新行为（R2 §6.5 的残留窗口）。断言「库里没变」，不只断言抛异常 |
| 7 | 撞槽返回 None | 先占住 `slot=1`，再用有效令牌插 `slot=1` → 返回 `None`、不抛、`COUNT` 不变 | 新行为（§5.5） |
| 8 | 只补缺额 | `requested=5`，预置位置 0/2/4 → 跑完 `COUNT=5`，替身只被调 2 次 | 新行为 |
| 9 | 列表不 N+1 | 同一笔记本 1 套与 5 套时，`list_for_notebook` 的查询条数**相等**（今天各 2，R3 后各 3） | 回归锁（防「每套一次 count」） |
| 10 | 迁移幂等 | `apply()` 连跑两次：第二次 `backfilled=0`、`column_added/index_created` 皆 False；两行同刻的行拿到**两个不同的非 NULL 位置**（不要求具体次序，§3.3） | 新行为 |
| 11 | 不变量成立 | 对本用例用户的所有套卡跑 §8.2 的 SQL，返回 0 行 | 新行为（所有路径跑完的兜底） |

### 8.2 能证明「不会多出题」的不变量 SQL

期望 **0 行**。四条 `HAVING` 各对应一个改前会坏的地方：

```sql
SELECT s.id, s.title, s.requested_count,
       count(q.id)                 AS rows_total,
       count(q.slot)               AS slotted,
       count(DISTINCT q.slot)      AS distinct_slots,
       COALESCE(max(q.slot), -1)   AS max_slot
  FROM quiz_sets s
  LEFT JOIN quizzes q ON q.set_id = s.id
 WHERE s.user_id = :user_id
 GROUP BY s.id, s.title, s.requested_count
HAVING count(q.id) <> count(q.slot)                    -- 有产物行没有位置（改前 / 回滚期）
    OR count(q.id) > s.requested_count                 -- 行数越界（审计 #5 的形状）
    OR count(DISTINCT q.slot) <> count(q.slot)         -- 位置重复
    OR COALESCE(max(q.slot), -1) >= s.requested_count;  -- 位置越界
```

第一条是 v2 补的（必改 4）：`distinct(slot) <> count(slot)` 只比非 NULL，抓不住「回填过的行 + 回滚期间写的 NULL 行」同时存在。`count(q.id) <> count(q.slot)` 把两种都抓住。

### 8.3 杀进程（人工，必须做一次）

```powershell
cd E:\code\final-speedrun\backend
$env:QUIZ_WORKER_POLL_INTERVAL_S = "1"
# 不加 --reload：代码跑在子进程里，杀父进程杀不掉子进程
.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000
```

1. `POST /api/quiz-sets`（`requested_count=5`、`easy`、不勾资料）
2. 每 2 秒查 `COUNT(*)`，**在一半题落库之后**（2 或 3）`Stop-Process -Id <pid> -Force`
3. 同一条命令重启，等卡片进终态；若是 `partial`，点一次「补全」
4. 断言：§8.2 的 SQL 返回 0 行；终态 `completed` 时 `COUNT=5`

### 8.4 连点补全（人工，30 秒）

造一张 `partial`（`requested=3`、2 行）→ 连点「补全」5 次（间隔 200ms）→ 断言 `quiz_set_claimed` 只出现一次、最终 `COUNT=3`、`status=completed`、§8.2 的 SQL 0 行。

命令：

```powershell
cd E:\code\final-speedrun\backend
.venv\Scripts\python.exe migrations\020_quiz_slot.py
.venv\Scripts\python.exe -m pytest -q tests\test_quiz_slot.py
.venv\Scripts\python.exe -m pytest -q                  # 基线 318
.venv\Scripts\python.exe -m pytest -q -m integration    # 基线 131
```

（基线取自 `docs/STATUS.md` 的「数字」一节，R2 收尾时是 318 / 131。）

---

## 9. 风险与回滚

### 9.1 风险

| 风险 | 严重度 | 处置 |
|---|---|---|
| 回填把老行的位置按 `created_at` 定下来，同刻两行谁先随机 | 低 | 不影响任何用户可见顺序（§3.3）：详情仍按 `created_at, id`，卡片数字由 `COUNT` 得 |
| 语句执行期间租约刚好过期，旧持有者插进一行 | 低 | 那一行占**唯一位置**，行数上界仍成立（§5.4）；最坏是多一道内容重复的题，而内容查重本来就是软的。裁决 4：不加锁 |
| `_save_quiz` 从 ORM 改成裸 SQL，漏列就是 `NOT NULL` 违例 | 中 | 列清单与 `models.Quiz` 对齐；JSONB 三列按 §5.1 第 6 条写；真落库用例（seam / materials）会当场红 |
| `finish` 先读后写，一旦有人删掉产物行租约条件就失效 | 中 | 写进 `finish` 的注释；用例 6 是它的回归锁 |
| `failed_count` 语义收窄（只数这一次），旧读者会误读 | 低 | `JobProgress` 注释与 `STATUS.md` 一起改（附录 C） |
| 集成测试与共享库耦合：忘了跑 020 就全红 | 中 | §7.4；`test_quiz_slot.py` 加一条「列不存在就 skip 并提示跑迁移」的前置检查 |
| 迁移瞬间锁表 | 低 | 24 行，秒级。10 万行以上再换 `CREATE INDEX CONCURRENTLY`（不能跑在事务块里） |

### 9.2 回滚（v1 那句「回滚代码即可」是错的，重写）

`slot` 可空，回滚到 R2 之后**代码能跑**：旧 `_save_quiz` 照样插行，只是不带位置。但「能跑」不等于「没事」：

- 回滚期间写出的行 `slot IS NULL`，**不占任何位置**。这时点「补全」，空位 SQL 认为那些位置是空的 → 会为它们再出一道 → 同一套里出现内容重复的两行，或者行数超过 `requested`。§8.2 的第一条 `HAVING` 就是为这个准备的。
- **重跑 020 不能修好它**：回填把 NULL 行排在 `max(slot)` 之后，于是 `requested=5` 的卡变成 6 行、`slot=5` 越界，第二、四条 `HAVING` 同时亮红。v1 写的「再跑一次 020 就行」是假的。

两条带代价的选项，部署时选一条写进发布说明：

| 选项 | 做法 | 代价 |
|---|---|---|
| A（推荐） | 回滚期间**停掉出题**：`QUIZ_WORKER_ENABLED=false` + 前端隐藏「生成 / 补全」，只保留做题 | 回滚窗口内不能出新题 |
| B | 回滚期间允许出题，但回滚结束后**人工处理 NULL 行**：先按 §8.2 找出它们，逐条核对是「重复的一份」还是「真的缺的那一位」——前者删掉、后者手工写 `slot = 下一个空位` | 手工活；**删题行会级联删掉这道题的做题历史**（`user_quiz_history.quiz_id` 是 `ON DELETE CASCADE`），所以删之前先确认那题没人答过 |

真要删位置（只在确认不需要保留时）：

```sql
DROP INDEX IF EXISTS ux_quizzes_set_slot;
ALTER TABLE quizzes DROP CONSTRAINT IF EXISTS quizzes_slot_non_negative;
ALTER TABLE quizzes DROP COLUMN IF EXISTS slot;
```

---

## 10. 明确不做

| 不做 | 理由 |
|---|---|
| C² 自适应难度 | 与「不重复出题」正交 |
| 结构感知切分 / `chunks(file_id, chunk_index)` 唯一约束 | 属于「按小节分题」那条线，要重切 + 重算 embedding；R3 只碰 `quizzes` |
| 出题质量（`evidence` 接线、难度阈值、`max_tokens`） | 独立待办 |
| 同题重复的硬约束 | 库里已有 2 组同题行；题干不是业务键（§3.4） |
| 插入前再查一次租约以省掉无用的 LLM 调用 | 租约丢失是罕见路径，每题多一次查询换不回来（R2 §6.3.1：沉没成本不记账） |
| `FOR SHARE` 锁 `quiz_sets` | 裁决 4 |
| 详情按 `slot` 排序、接口暴露 `slot`、改前端文案 | 裁决 2、§3.5、裁决 1 |
| 把出题计划落库（`quiz_slots` 表） | 方案 §7 方案乙 |
| 优雅关停 / `CancelledError` 收尾 | R4 |

---

## 11. 施工顺序（5 个提交）

依赖修好了：**产物行守卫（c2）在 `finish` 的推导（c3）之前**，所以 c2 单独部署时不会出现「`finish` 先读后写、而守卫还没上」的窗口（必改 5）。

| # | 提交 | 内容 | 单独可验收的点 |
|---|---|---|---|
| c1 | `feat(quiz): 题目加槽位列与唯一约束（迁移 020）` | 迁移 020（四步）；`models.Quiz` 加 `slot` 与同名唯一索引 | 用例 10（迁移幂等）绿；`pytest -q` 全绿（零行为变化）；§8.2 的 SQL 对现有 8 套卡 0 行 |
| c2 | `feat(quiz): 产物行条件写，按空位出题` | `_save_quiz` 的租约条件 + `slot` + `ON CONFLICT` + 三分支；`generate_quiz_with_verification` 透传 `slot`/`lease_token` 与 `except LeaseLost`；`free_slots()`；`_run_pipeline` 改 `for slot in slots`，删掉 `generated_count` 那一笔；`duplicate` 写 `slot` | 用例 1（改前红）、5、6、7、8 绿；`finish` 此刻仍收调用方给的派生计数（worker 用 `requested - len(slots) + 本次插入数` 推），所以行为与改前等价 |
| c3 | `feat(quiz): 计数与终态改由产物行推导` | `_summary` 加 `generated` 入参 + 全部调用点；`list_for_notebook` 的 `GROUP BY`；`finish` 自读（§4.6）；`_fail_quietly` 走推导（§4.4）；`reclaim_expired` 刷 `generated_count` | 用例 2、3、9、11 绿；§8.2 的 SQL 仍 0 行 |
| c4 | `feat(quiz): 认领归零失败计数，收窄认领返回` | `claim`/`claim_next` 加 `failed_count = 0`；`_claim_row` 与 `RETURNING` 只回 `id, lease_token`；`_WRITABLE_FIELDS` 删 `requested_count`（裁决 5）；删 `_is_missing_set` | 用例 4（改前红）绿 |
| c5 | `docs(quiz): R3 口径同步` | `STATUS.md`（状态写入 SQL 仍是四条、计数由 `COUNT` 推导、`failed_count` 只数失败）、`quiz-set-design.md`、`api/quiz_sets.py` 与 `api/quizzes.py` 的注释、两个 worker/service 文件头、`migrations/README.md` 补 016/018/019/020（裁决 7：**独立一行，不混进 c1**） | 文档里再没有「只补 `requested_count - generated_count`」；两个基线不掉 |

为什么 c2 在 c3 之前而不是反过来：`finish` 的推导依赖「只有我能插产物行」，而这条由 c2 的守卫提供。c2 单独部署时 `finish` 还没改，退化成「调用方给数」，与改前等价；c3 落地时守卫已经在位。

---

## 12. 裁决与遗留

### 12.1 已裁决（v2 起不再讨论）

| 项 | 裁决 | 落点 |
|---|---|---|
| `failed_count` 语义 | 「缺额」与「失败」分开；`failed_count` 只数失败，认领归零 | §4.2 |
| 详情按 `slot` 排序 | 不按，保持 `created_at, id` | §2.3 |
| `slot` 必填 | 必填，漏传 `ValueError` | §5.3 |
| 插入 `FOR SHARE` | 不加 | §5.4 |
| `_WRITABLE_FIELDS` 删 `requested_count` | 删 | §4.3、c4 |
| 终态刷缓存 | 刷，但只有 `generated_count`（`failed_count` 非派生） | §4.8 |
| README 补 016/018/019 | 补，独立一行 | c5 |
| `_fail_quietly` 走推导 | 必须 | §4.4 |

### 12.2 仍然待定（不挡实现，落地前给个默认）

1. **`_plan_quiz_sources` 的知识点在「补洞」时的重排**（§2.3）。默认行为：重算，允许同一个位置换知识点。若将来要「位置与知识点固定绑定」，那是方案 §7 否掉过的路，需要重开。
2. **`failed_count` 在「知识点不够」场景是否该显示**（§4.2）。现在它会是 0，而 `error_message` 说清了原因。要不要给这类卡一个不同的文案，属于前端。
3. **回滚选项 A / B 选哪个**（§9.2）。默认 A（回滚窗口停出题），因为 B 的手工步骤会连带删做题历史。
4. **`test_quiz_generation_seam` 等直接调用方补 `slot` 时用什么值**（§5.3）。默认：用「该套当前空位列表的第一个」，没有空位就 `pytest.skip`。

---

## 附录 A：现状锚点（HEAD `9a76881`，行号已核对；全文档只有这一处带行号）

| 位置 | 内容 |
|---|---|
| `services/quiz_set_service.py:11-22` | 文件头「四条状态写入 SQL」表 |
| `:98-113` | `_WRITABLE_FIELDS`（`:103` requested_count、`:104-105` 两个计数） |
| `:172-184` / `:186-248` | `update_fields` / `_write`（`:227` SQL、`:231-239` 令牌守卫） |
| `:250-265` | `snapshot`（`:261` 调 `_summary`） |
| `:289-321` / `:339-376` | `claim`（`:308` RETURNING）/ `claim_next`（`:364` RETURNING） |
| `:439-475` | `reclaim_expired` |
| `:477-508` | `finish_satisfied`（`:483-486` 过宽注释、`:493` 写 generated_count） |
| `:536-567` | `mark_manual_retry` |
| `:597-622` | `finish`（`:600-604` 签名、`:617` 状态判定） |
| `:706-724` | `list_for_notebook`（笔记本 + 套卡两条查询） |
| `:726-755` | `detail`（`:738-744` 题目列表、`:750-754` `_summary`） |
| `:774-802` | `fill_failures`（`:790`、`:802` `_summary`） |
| `:804-869` | `duplicate`（`:843-857` 复制题目行，不写 slot） |
| `:901-908` / `:932-950` | `_claim_row` / `_summary`（`:941-942` 两个计数） |
| `workers/quiz_generation_worker.py:16` | docstring「只补 `requested_count - generated_count`」 |
| `:227-228` | 认领日志的 generated / requested |
| `:252-275` | `_claim_auto_retry`（`:272` missing 日志） |
| `:304-307` | 读两个计数 + missing |
| `:321-326` | 「知识点不够就少出」 |
| `:332` | `for index in range(missing)` |
| `:345-347` | `except LeaseLost: raise` |
| `:348-368` | 单题失败：写 failed_count + error_message |
| `:370-386` | `generated += 1` + 写 generated_count |
| `:388-410` | `finish(...)` + `quiz_set_finish_rejected` |
| `:469-491` | `_fail_quietly`（写死 `QUIZ_SET_FAILED`） |
| `:519-528` | `_track` 的 done 回调 |
| `services/quiz_generation_service.py:1131-1273` | `generate_quiz_with_verification`（`:1253-1268` 两条 `except`） |
| `:1368-1466` | `_save_quiz`（`:1433-1435` 存在性检查、`:1437-1455` 同题查重、`:1457` 裸 INSERT、`:1458-1464` IntegrityError） |
| `:1469-1481` / `:1484-1490` | `_quiz_row` / `_is_missing_set`（c2 换掉插入后没人用，c4 删） |
| `:1105-1125` / `:533-568` | `_point_usage` / `_plan_quiz_sources` |
| `storage/models.py:361-365` / `:405-409` | 两个计数列 / `QuizSet.__table_args__` |
| `:417-452` | `Quiz` 列与 `__table_args__`（`:450` `idx_quizzes_set`） |
| `domain.py:96-110` | `quiz_set_terminal_status` |
| `api/quizzes.py:339-343`、`:379-383` | 旧 job-progress 的 `failed` |
| `api/quiz_sets.py:265` | docstring「只补 `requested_count - generated_count`」 |
| `frontend/src/lib/quiz-set-cards.ts:66-68`、`:95-97` | `已生成 x/y`、`y 道失败` |
| `frontend/src/components/ArtifactRail/index.vue:236-241` | `y 道失败` 只在 `partial` 卡渲染 |
| `migrations/README.md:12-19` | 顺序表（停在 014） |

## 附录 B：新增 / 改名的东西

| 类别 | 名字 | 位置 |
|---|---|---|
| 方法（新） | `QuizSetService.free_slots(set_id) -> list[int]` | `quiz_set_service` |
| 方法（新，私有） | `_counts(session, set_ids) -> dict` | `quiz_set_service` |
| SQL（改） | `_save_quiz` 的 `INSERT … SELECT … WHERE 租约` + `ON CONFLICT DO NOTHING` | `quiz_generation_service` |
| 查询（新） | 插入 0 行后的三分支确认 | `quiz_generation_service` |
| 方法（改） | `finish(set_id, *, lease_token, error_message=None)` | `quiz_set_service` |
| 方法（改） | `_summary(row, generated)` | `quiz_set_service` |
| 函数（改） | `_quiz_row(quiz)` 多回 `slot` | `quiz_generation_service` |
| 索引（新） | `ux_quizzes_set_slot`（`UNIQUE (set_id, slot)`） | `models.py` + 迁移 020 |
| 列（新） | `quizzes.slot integer` | 同上 |
| 日志（新） | `quiz_slot_already_filled`（warning） | `quiz_generation_service` |
| 日志（新） | `quiz_save_unexplained`（error，防御分支） | 同上 |
| 日志（新） | `quiz_slots_selected`（一轮开始记 requested / free / capped） | `quiz_generation_worker` |
| 日志（删） | `quiz_set_claimed` 的 `generated` 字段 | `quiz_generation_worker` |

## 附录 C：机械改动清单（别漏）

| 文件 | 改什么 |
|---|---|
| `tests/test_quiz_set_worker.py` | 替身 INSERT 补 `slot`（否则空位不减少，「只补缺额」用例会多调）；`test_worker_ends_failed_and_auto_retries_exactly_once` 的 `failed_count == 2` 改成 `1`（认领归零）；5 处 `finish(...)` 改成新签名（先插产物行再收尾） |
| `tests/test_quiz_set_lease.py` | 直接 INSERT 的地方补 `slot`；`finish(...)` 改新签名 |
| `tests/test_quiz_set_service.py` | 造行补 `slot`；`finish(...)` 改新签名（多处） |
| `tests/test_quiz_sets_api.py` | 直接 INSERT 补 `slot`；`finish(...)` 改新签名 |
| `tests/test_quiz.py` | INSERT 补 `slot`，或显式 `NULL` 并注释「这条用例不走出题管线」 |
| `tests/test_quiz_generation_seam.py` / `test_quiz_outside_tx.py` / `test_quiz_materials.py` | 直接调 `generate_quiz_with_verification` 的地方补 `slot` / `lease_token`（§5.3 必填） |
| `docs/STATUS.md` | 状态写入 SQL 仍是四条（补一句「计数由 `COUNT(quizzes)` 推导，列是缓存」）；`failed_count` 只数失败；「y 道失败」口径；测试基线数字 |
| `docs/quiz-set-design.md` | 计数口径与「只补 `requested_count - generated_count`」 |
| `docs/ROADMAP.md` | R2–R5 那一行、数据现状那一行 |
| `api/quiz_sets.py`、`api/quizzes.py` | docstring / `JobProgress` 注释 |
| `services/quiz_set_service.py`、`services/quiz_generation_service.py`、`workers/quiz_generation_worker.py` | 文件头 docstring（「只补空位」「产物行带租约」「计数由推导」） |
| `domain.py` | 四条写入 SQL 守卫表下补一句「计数是缓存，判据用 COUNT」 |
| `migrations/README.md` | 补 016 / 018 / 019 / 020 四行（裁决 7，独立提交） |
