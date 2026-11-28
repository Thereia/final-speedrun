# 对「长任务兜底统一方案」的对抗评审

> 评审对象：`docs/archive/plan-task-reliability.md`（主审）、`docs/audit-agent-fallbacks.md`、`docs/research/research-long-task-reliability.md`。
> 只评审，不改代码、不改被评审文档。长文存档，正文要点已同步在回复里。
> 已核对代码：`backend/workers/quiz_generation_worker.py`、`backend/services/quiz_set_service.py`、`backend/parsers/ingestion.py`、`backend/parsers/embedding.py`、`backend/main.py`、`backend/storage/models.py`、`backend/services/quiz_generation_service.py`、`backend/config.py`、`backend/llm/chat.py`。

---

## 0. 总判

方案方向正确，但**有一个会被误解成"已解决"的硬伤**，以及**三处我不同意、而你自己没有列出来的取舍**。逐条见下。

---

## 1. 逐层找漏洞

### I1（能推导的状态不落列）—— 成立，但措辞有个边界坑

「`generated_count` 由 `count(quizzes)` 推导」在你这个系统里是对的，因为**题只增不删不换套**（`Quiz.set_id` 写死，删卡是整卡级联删）。I1 的成立依赖这个不变式，但文档没写出来。一旦将来加「删单题 / 挪题到别的套卡」，`count(*)` 就不再等于 `generated_count`，这条不变式当场失效。

- 失效条件：任何"题行可变"的操作（单题删除、跨卡移动、题行被部分覆盖）。
- 等价替代：没有更简单的。缓存的 `generated_count` 列 + 对账是**更复杂**的方案，I1 是对的（见 §2-B）。
- 建议：把「题目行不可变（只增、只随卡级联删）」作为 I1 的前置条件显式写进文档，否则后人照着 I1 去删题就崩。

### I2（外部调用出事务）—— 成立，且是你最该先做的一条

现状反例核实无误：`quiz_generation_service.py:1170` 的 `async with self._session()` 包住了整段 `_generate_quiz_by_llm` + `_verify_difficulty_by_glm`，直到 `_save_quiz` 的 `:1397` 才 commit。一条连接被攥在整个重试循环上，推算单题最长 5400s。这条没有任何争议。

补充一个审计没点到的事实：**这层是同一个连接对象还是连接池？** `get_session` 是 SQLAlchemy async session，`async with` 里的事务持有的是连接池里的**一条连接**，不是锁表。所以危害是「连接被占住导致池耗尽」，不是「锁住别人的写」。审计第 2 条说"30 张卡耗尽池"是对的，但要精确：**耗尽的是连接，不是行锁**。你的 I2 结论不变，但理由要写对——不然读者会以为有锁竞争问题。

### L1（call_with_policy）—— 有一个你方案里没覆盖的失效场景

你的四件事（deadline / 分类 / 退避 / 形状校验）都对，但**缺了「连接复用」这一项**。现在 `ChatClient` 是进程级单例（`config.py:112 get_chat_client`），底层 httpx 连接池是同步的，而 embedding 调用（`embedding.py`）走的是 zhipuai SDK 的同步 `client.embeddings.create`，直接阻塞事件循环。你的 L1 收进 embedding 调用没问题，但要注意：**embedding 的同步阻塞不是"加个超时"能解决的**，必须 `to_thread`。审计第 4 条已经点破，但你的 L1 表格里把 `#4` 标成「L1 + to_thread」，`to_thread` 不在 L1 的职责清单里。这是个归类小错，落地时别漏。

### L2（单事务 + 业务唯一键）—— 方向对，但 `slot` 唯一约束有一个你没算到的问题

`quizzes(set_id, slot)` 唯一约束是这次最该补的结构，判断正确。但有三个没写出来的点：

1. **`slot` 怎么分配？** 现在生成是"逐题 append + `generated_count` 自增"。改成 slot 后，`slot = 当前 count(quizzes)`。但**重试补缺额**时，`_run_pipeline` 的 `missing = requested - generated`，如果之前第 3 题失败、第 4 题成功，补第 3 题时 slot 该填几？如果按 `count` 顺延，会得到 `slot=4` 与已存在的第 4 题冲突。**slot 的语义必须是"题目的逻辑位置"而不是"插入顺序"**，否则唯一约束会把合法的补缺额挡掉。这是设计缺口，不是小问题。

2. **slot 唯一约束兜不住"旧持有者写脏数据"**（见 §2-A），它只保证"同一 slot 只有一行"，不保证"这一行是新的持有者写的"。你把两件事合并成了一个结论。

3. **chunks 唯一约束**：审计说 `chunks(file_id, chunk_index)` 要加唯一，但你现在 `models.py:162 Chunk` 只有 `ix_chunks_file` 索引，没有唯一约束。加是对的，但注意 `chunk_index` 来自 `parsed.chunks`，解析器若产生重复 index 会直接撞约束——这是好约束，但要确认解析器 index 确实唯一（我没验证，标注）。

### L3（认领 + 租约 + 常驻收敛）—— 认领 SQL 有一处真实的竞态漏洞

你的认领 SQL 是子查询 `SELECT id ... FOR UPDATE SKIP LOCKED` 再 `UPDATE`。这在 PG 里是**对的**，但有一个细节：**子查询里没有 `next_visible_at <= now()` 之外的状态过滤重入问题**。具体地：

- 你的 `attempt` 字段现在是 `auto_retries_used`（`quiz_set_service.py` 的 `claimable_ids` 用 `auto_retries_used < limit`）。两者语义不同：`attempt`（认领次数）和 `auto_retries_used`（自动重试次数）。你文档 §3 把 `attempt` 当"被认领过几次"，但现有代码里**没有 attempt 字段**，只有 `auto_retries_used`。落地时别把这两个混成一个——`attempt` 要防的是"无限重跑"，`auto_retries_used` 要防的是"自动重试无限"，一个是租约层、一个是策略层。

- **更大的漏洞**：你的收敛循环第 1 条"超租约 running → pending"，用的是 `heartbeat_at` 判断。但现在**心跳是"每生成一道题刷一次"**（`worker:220`），单题最长 5400s。你方案说"心跳 ≤ 租约/3"，但**出题循环里心跳和 LLM 调用是同一个协程、串行的**（`_run_pipeline` 里 `for index in range(missing)` 里先 `update_fields(heartbeat_at=...)` 再 `await generate_quiz`）。也就是说：**只要 LLM 调用阻塞，心跳就停**。这是审计第 3 条点破的「心跳粒度错配」的根本原因。你的 L3 说"心跳 ≤ 租约/3"但**没说要让心跳和 LLM 调用解耦**（后台定时刷）。不加这一句，你的心跳规则在单题长跑下仍然失效。

### L4（批量维护）—— 有一处"拒绝"逻辑会误伤

"与在途任务冲突时拒绝并给人话"——你要查"该文件是否被 pending/running 的套卡引用"。但 `quiz_sets.source_file_ids` 是 JSONB 数组，`files` 也可能被 `notebook_files` 引用。你的重切是"改 chunks + embedding"，而**在途出题可能正在读这些 chunk 的 evidence**（`_prepare_sources` 抽样）。如果重切删了 chunk 再插，出题管线拿到的 `source_chunk_ids` 就指向已删的行（`source_file_id` 有 `ON DELETE SET NULL`，但 `source_chunk_ids` 是 JSONB 裸数组，没有外键）。所以「拒绝」判断要覆盖"该文件被任何 running 套卡的 source_file_ids 引用"，不光是 `files` 行本身。这个边界文档没写清楚。

### 优雅关停—— 有一个 uvicorn 语义上的坑

你的方案说"把租约显式置为过期，让下一轮收敛立刻接手"。但**下一轮收敛在同一个进程里，进程正在关停**——"下一轮"根本不会来，除非是另一个进程。单进程部署下，把租约置过期只是让**下次启动扫描**能立刻接手，不是"让常驻收敛接手"。你文档里横切段说"让下一轮收敛立刻接手"，在单进程里是错的——应该是"让下次启动的 recover 立刻接手"。措辞要改，否则落地时有人会以为关停时有别的进程兜底。

另外 `timeout-graceful-shutdown` 设有限值：正确，但**值要 ≥ 最长单步耗时**（你调研第 14 条自己也写了）。而单步最长 5400s（90 分钟），关停不可能等 90 分钟。所以正确顺序是：**关停时先取消在途生成、让它们走 `_fail_quietly` 或主动交还租约，再给一个短的 grace**。你的横切段没写"先取消在途生成"这一步，只写了"等在途到超时"。在途是 90 分钟的 LLM 调用，等不到超时，必须主动取消。

---

## 2. 三处不主流取舍的逐条判断

### A. 不做 fencing token —— **部分成立，但有一个真实的脏写窗口，且 slot 约束兜不住**

结论：**在"旧持有者卡在 LLM 调用、租约过期、新持有者接手并写完、旧持有者恢复继续写"这个具体场景下，你的 `WHERE lease_expires_at > now()` 能挡住旧持有者的**状态写入（`transition` 带 `WHERE status=...` 会失败），**但挡不住它已经打开的那个 `session` 里的 `_save_quiz` commit**。

精确分析（这是你点名的场景，我给你把机理讲透）：

1. 旧持有者 A 在 `_run_pipeline` 里，`async with self._session()` 已经打开（`quiz_generation_service.py:1170`），拿到连接，正在等 LLM。
2. 租约过期，新持有者 B 认领，把 `status` 改成 `running`（B 自己的 owner），开始写题。B 写的题行 commit 了。
3. A 的 LLM 返回，A 调用 `_save_quiz(...session=session)`，`session.add(Quiz(...))`，然后 `session.commit()`（`:1397`）。

**关键问题：A 的 `_save_quiz` 里没有任何 `WHERE lease_expires_at > now()` 条件。** 它就是一个裸 INSERT。A 的 session 还活着（连接没断，事务还在），commit 会成功，题行被写进 `quizzes`。

- 你的「每次写带 `lease_expires_at > now()`」只在 `quiz_set_service._write` 的 `transition`/`update_fields` 路径上成立（那是改 `quiz_sets` 表）。**写 `quizzes` 表（产物行）根本不走这个条件**。所以 A 恢复后写的脏题行，`WHERE` 条件拦不住。
- `slot` 唯一约束能不能兜？**不能完全兜**。slot 唯一约束保证 `(set_id, slot)` 唯一。如果 A 和 B 都往同一个 slot 写，第二个会 `IntegrityError`——但**A 用的是旧 slot 编号**（A 的内存里 `generated` 是旧值），B 已经推进了 slot。A 写 `slot=旧值`，可能撞上 B 已经写过的 slot → IntegrityError（恰好挡住），也可能 A 的 slot 恰好是 B 还没写的空位 → A 成功写进去，多出一行。

所以结论是：**你的 fencing 等价性在这个场景下不成立**，因为你的 fencing 条件只覆盖了 `quiz_sets` 的状态列，没覆盖 `quizzes` 的产物行。slot 约束是概率性的兜底，不是确定性的。

**但**——这是关键的第二层判断——**这个场景在你系统里几乎不会发生**，因为：

1. 旧持有者 A 的 `_save_quiz` 用的是 `async with self._session()` 里的 session，A 卡在 LLM 期间，A 的 session 是**打开状态**，但**A 的心跳停了**（串行协程，见 L3 漏洞），所以租约会过期，B 会接手。
2. B 接手后，A 恢复，A 的 `_save_quiz` 会 commit。**但** A 的 `_run_pipeline` 里，`_save_quiz` 之后还有 `update_fields(generated_count=...)`，那个走 `transition`/条件写，会失败。所以 A 会写出一行题 + 计数写不进去 → 状态撒谎（回到审计第 5 条的样子）。

**所以真正的结论是**：不做 fencing token 在"单进程、无 GC 停顿、协程调度"的前提下**可以接受**，因为旧持有者 A 的 LLM 调用返回后，它**还在同一个进程的协程里**，没有 Kleppmann 说的"GC pause 后进程恢复"那种**进程级**停顿。协程不会像线程那样被调度器随机冻结 90 分钟。真正的风险是**多进程部署**（`--reload` 或未来多 worker），那时 A 和 B 在不同进程，A 的进程可能真的被 GC/OS 冻结，恢复后继续写。

**判定：条件下成立。** 在"严格单进程 + 协程 + 产物行也带上租约条件写"时等价于 fencing；在"多进程或产物行无条件写"时不成立。你现在的方案缺了"产物行也带条件"这一半，所以**不成立**。最小补法：让 `_save_quiz` 在同一个 `async with self._session()` 里先 `SELECT ... WHERE lease_expires_at > now()` 校验，或者干脆把"写题行"和"校验租约"放进同一个事务 + 条件 UPDATE。

参考（你自己调研里也有）：Kleppmann 的原话，以及 PostgreSQL 的 advisory lock 是 que 的选择——但 que 的 advisory lock 是**会话级**，进程死了自动释放，这其实是一种更简单的 fencing。你的"同库 + 条件写"思路对，但漏了产物行那一半。

### B. 放弃 generated_count 列，全 count 推导 —— **成立，代价可接受，且有一个折中比你说的更好**

列表页代价：`list_for_notebook` 现在一次返回 `_summary(row)`，每个 `_summary` 里 `generated_count` 是列。改成推导后，**每套一次 `count(quizzes WHERE set_id=...)`**。一个笔记本几十套卡，每套一次 count = 几十次索引扫描（`ix_quizzes_set` 在 `set_id` 上）。代价是**几十次 ~几十微秒的索引查询**，不是 N+1 到"慢"的程度——因为你已经有 `ix_quizzes_set` 索引，`count(*)` 走索引不回表。

但**有比"每套一次 count"更好的折中**，你文档没写：

- **单条 SQL 的 `GROUP BY set_id`**：`SELECT set_id, count(*) FROM quizzes WHERE set_id IN (列表里的 set_id) GROUP BY set_id`。一次查询拿到所有套的计数，不是每套一次。这是标准做法，代价从"几十次查询"降到"1 次查询"。
- 物化视图 / 缓存列 + 对账：**过度**。你的数据量（本地、单用户、几十套卡）下，一条 GROUP BY 就够了，物化视图和缓存列都是"为 0.01% 的性能损失引入一致性风险"。

**判定：成立。** 放弃 `generated_count` 列是对的，但落地时别逐套 count，用一条 GROUP BY 批量算。你文档 §6-B 说"每套一次 count"，把它升级成"一条 GROUP BY"就能同时拿到"一致"和"不 N+1"。

### C. 自研 reconciler，不引入 Temporal/Celery —— **成立，且你的判断条件基本正确**

**判定：成立。** 一个开发者、两个长任务、单库、无跨服务补偿，引入 Temporal 的运维成本（服务端集群、worker 进程、确定性约束）确实大于收益。你的调研第 1.4 节档位判断是对的。

**反转条件**（你要的精确边界）——当**任何一个**成立时，重新评估：

1. **出现跨服务补偿**：比如"出题成功后要调第三方服务、失败要回滚"——Saga 手写补偿开始比 Temporal 的普通控制流贵。
2. **任务要跨天等待或人工审批**：Temporal 的 Timer 跨重启有效，你自研的"退避 + 重扫"在"等 3 天"这种尺度上要用轮询模拟，开始变丑。
3. **要可重放**：如果你需要"回到第 3 步重新跑一遍（因为模型升级要重出所有题）"，Temporal 的 Event History + Replay 就值回票价。
4. **视频渲染**（你点名的）：视频渲染本身不触发反转——它还是"一个长任务 + 租约 + 幂等键"就能覆盖。触发反转的是**视频渲染需要跨服务**（比如调一个独立的渲染服务、结果异步回传、失败要补偿），或者**渲染时长跨天**（租约要设到小时级，自研的"租约 = 最坏单步"开始失控）。

**你漏掉的判断**：视频渲染是 CPU/IO 密集，可能要从 asyncio 挪到独立进程/独立 worker（不同时抢占事件循环）。这本身**不是**"引入 Temporal"的理由，是"引入第二个 worker 进程"的理由。你的自研 reconciler 要能管**多个 worker 进程**，这比"单进程 reconciler"复杂一点，但远没到 Temporal 的量级。

---

## 3. 你没有意识到的第四、第五处不主流取舍

你只列了三条，我找到三处你没列、但同样"不主流"、且有一处是硬伤的：

### 第四处（硬伤）：把「状态迁移」和「计数/心跳写入」分成两个不共享事务的路径，且 `update_fields` 无条件写

`quiz_set_service._write` 在 `allowed_from` 为空时，`UPDATE ... WHERE id = :set_id` **没有任何状态条件**。审计第 3 条点破了 `finish()` 的返回值被丢，但**更深的问题**是：`update_fields(generated_count=...)` 在卡已经被判成 `interrupted` 之后**仍然能写进去**（`WHERE id=...` 无条件命中）。这就是"状态撒谎"的机制根源：状态列走 `transition`（有条件），计数列走 `update_fields`（无条件），两者可以互相矛盾。

你方案里 I2 说"读快照 → 关事务 → 调外部 → 开事务写一行"，但**没规定"写计数时必须带 `WHERE status='running' AND lease 有效"**。这是第四处不主流取舍（主流是"所有写都带租约/状态条件"），且它是你方案的一个**实际漏洞**，不是可讨论的取舍。

### 第五处：`owner` 字段用「进程标识」而不是「租约令牌」，无法区分"同一个进程的两次认领"

你 §3 说 `owner` 是"谁在跑（进程标识，便于排查）"。但 `owner` 如果是进程名/pid，**同一进程内 `--reload` 或重启后 pid 复用**，`owner` 无法区分"这次认领"和"上次认领"。fencing 需要的是**每次认领递增的令牌**（monotonic token），不是进程标识。你把 fencing 的载体（token）和排查的载体（owner 名字）混成了一个字段。这直接削弱了你在 §6-A 里"等价于 fencing"的论证——因为你根本没有一个随认领递增的令牌，只有 `lease_expires_at`（时间戳）。

### 第六处：`next_visible_at` 退避和 `attempt` 上限，会让「用户手动重试」也被「自动退避」挡住

你 §3 加 `next_visible_at`（失败重试不立刻重抢），但现有代码里**用户点「补全」**（`fill_failures`）走的是 `transition(..., QUIZ_SET_RUNNING)`，没有退避。如果引入 `next_visible_at` 统一挡住认领，用户点补全后要等退避窗口，体验倒退。需要区分「自动重试的退避」和「用户主动触发」——后者不该退避。文档没写这个区分。

---

## 4. 方案与缺陷的覆盖关系（审计 10 条核对）

逐条核对你的 §4 表：

| 审计条目 | 你的判定 | 我的核对 |
|---|---|---|
| #1 连接攥在 LLM 循环 | I2 | ✅ 正确，且 I2 是最优先 |
| #2 running 只靠启动扫 | L3 常驻收敛 | ✅ 正确 |
| #3 心跳 vs 租约错配、finish 返回值丢 | L3 | ⚠️ 部分对。**finish 返回值丢的根治是"计数写带状态条件"，你的 L3 收敛第 3 条能"事后修复死在收尾前"，但**没有堵住 `update_fields` 无条件写**这个根源（见第四处取舍）。判定过高。 |
| #4 同步 embedding 阻塞 | L1 + to_thread | ⚠️ `to_thread` 不在 L1 职责里，归类错，但方向对。 |
| #5 题行与计数两事务 | I1 + L2 slot | ✅ 正确，这是你方案的核心价值。 |
| #6 Redis 挂 health 仍 200 | 独立 | ✅ 正确，确实与长任务无关。 |
| #7 删号三步非原子 | 独立 | ✅ 正确，业务事务边界，与长任务编排无关。 |
| #8 并发轮次无串行化 | 独立 | ✅ 正确，对话链路，与长任务无关。 |
| #9 上传无体积上限 | L1（输入校验） | ⚠️ **错判**。上传体积上限是**文件上传边界的资源保护**，和"外部调用边界"（LLM/embedding 的 timeout/重试）**不是一回事**。把它归到 L1 是术语强行对号。它应该是一个独立的"上传边界校验"，或者归到 I2 的姊妹概念"资源持有段与长耗时段分离"。你的 L1 定义里没有"输入大小校验"。 |
| #10 后台任务不随关停 drain | 横切优雅关停 | ⚠️ 方向对，但见 §1 优雅关停的措辞坑（单进程下"下一轮收敛"不存在）。 |

**结论修正**：你说的"7 条被吃掉"实际是 **5 条干净吃掉 + 2 条（#3、#9）是勉强归类**。#3 的根治你没做全（漏了"计数写带条件"），#9 根本不是 L1 的事。

**审计没提、但代码里存在的长任务风险**（我额外看到的）：

1. **`_run_pipeline` 里 `CancelledError` 不继承 `Exception`**，所以 `except Exception` 兜不住取消。审计第 2.2 节最后一行已经点了这个（"`CancelledError` 不是 `Exception` → 任务被取消时兜底不跑"），但你 §4 表里没把它映射到任何层。优雅关停时取消在途生成，`_fail_quietly` 不会被调用，卡直接停在 running → 正好是你要"优雅关停"解决的场景里又制造了一个 running。**这条你方案没接住。**

2. **`schedule_generation` 的 `_background_jobs` 集合**（`worker:436`）只 `discard` 不 drain。你的横切段说"应用自己维护在途任务集合"，但**没有说 drain 这个集合**——只说了"停止认领新任务"。drain 的语义是"等它们到终态"，不是"discard"。落地时这个集合要 await。

3. **`_save_quiz` 的 commit 在 `async with self._session()` 里，但 `_run_pipeline` 的 `update_fields(generated_count)` 在**另一个** session**。所以「题已写、计数未写」的窗口不只在"进程被杀"时出现，在"LLM 慢、单题之间"也天然存在（每个 `generate` 和 `update_fields` 之间都是窗口）。I2 + slot 能根治，但你的方案要明确：**写题行和写计数（或写 slot 标记）必须同事务**，不只是"题行自己一个事务"。

---

## 5. 如果只能做三件事（风险 × 成本排序）

**必须先做的三件**：

1. **I2：把 LLM 调用移出 `async with self._session()`**（`quiz_generation_service.py:1170`）。理由：单题最长 5400s 攥一条连接，30 张卡耗尽池，全站 500，且**触发门槛低到"一个用户点出 50 道题"**。这是唯一一个"单个用户正常操作就能拖垮全站"的缺陷。成本低（改一处 session 边界），风险最高。

2. **R3 的核心：`quizzes.slot` + 唯一约束 + 计数改推导 + 写题行与写槽位标记同事务**。理由：审计第 5 条的"多出一道题"是**数据损坏**，不是可用性问题——`requested=5` 得 6 道题，用户看到 6 道但卡写 5，这个不一致会**永久留在库里**，且无法通过重试自愈。成本中等（加列 + 迁移 + 改 `_run_pipeline`），但它是唯一一个"数据层面撒谎"的缺陷。

3. **租约回收进常驻循环 + 心跳与 LLM 调用解耦（后台定时刷）**。理由：审计第 2 条"崩溃后 10 分钟内重启 → 永久 running"是**永久卡死**，用户没有任何出路（`fill_failures` 不接受 running，轮询器不看 running）。成本低（把 `recover_stale_sets` 从"启动扫一次"改成"轮询循环里每次调"），但**必须同时解耦心跳**，否则单题长跑时心跳停、租约错判又回来（审计第 3 条）。

**可以永远不做的两件**：

1. **引入 Temporal / Celery / 工作流引擎**。理由：你的规模（单开发者、两任务、单库、无跨服务补偿）下，引入成本远大于收益。除非出现 §2-C 的四个反转条件之一，否则永远不做。

2. **fencing token 发号服务 / 自研分布式锁**。理由：在"严格单进程 + 产物行也带租约条件写"的前提下，同库条件写已经够。真正的修法是让 `_save_quiz` 带条件（一行 SQL），不是引入一个发号服务。fencing token 的**载体**（每次认领递增的令牌）可以廉价地加进 `quiz_sets` 的 `owner` 字段，但**不需要独立的锁服务**。

---

## 6. 明确表态：反对什么

1. **反对 §4 表里把 #9 归到 L1**——上传体积上限不是外部调用边界，是输入资源保护，单独修。

2. **反对 §4 表里对 #3 的"已解决"判定**——finish 返回值丢的根治是"计数写带状态条件"，你的 L3 收敛第 3 条只能事后修复，不能事前阻止"状态撒谎"。你的方案没堵住 `update_fields` 无条件写这个根。

3. **反对 §6-A 的"等价于 fencing"结论**——它只在你把 `WHERE lease_expires_at > now()` 也加进**产物行（quizzes）的写入路径**时才成立；你现在只覆盖了 `quiz_sets` 状态列，产物行是无条件 INSERT，旧持有者恢复后能写脏题行。slot 约束是概率兜底，不是确定性兜底。

4. **反对横切段"让下一轮收敛立刻接手"的措辞**——单进程下关停时没有"下一轮"，只有"下次启动"。

---

## 7. 参数取值（算式，不是形容词）

### 租约（lease）≥ 最坏单步耗时

最坏单步 = 一次 LLM 生成 + 一次难度校验，各带重试。

- 单次 LLM 调用：`_ask_json` 里 HTTP 读超时 300s，`_generate_quiz_by_llm` 内部最多 2 次 × `_ask_json`（`quiz_generation_service.py:655`），每次 3 次 HTTP（`llm/chat.py:101` 的 `max_retries` 相关，实际 `_create` 里 `max_retries + 1` 次）。
- 推算单题最长 = 外层 3 次重试 × 2 次（生成+校验）× 3 次 HTTP × 300s = 5400s（审计已算，核对一致）。

所以**租约若按"最坏单步"设，得 ≥ 5400s ≈ 90 分钟**。这显然不现实——90 分钟租约意味着崩溃后最长 90 分钟才回收，违背你"30 秒恢复"的目标。

**正确做法是把"最坏单步"从租约里拆出去**（你调研第 8 节推断 5 自己都说了要拆 Start-To-Close 和 Heartbeat）：租约管"进程还活着吗"，不该管"这一步要跑多久"。

- **心跳租约（lease）**：取"进程还活着"的量级，参照 kubelet 40s / Kafka 常见 10–45s。建议 **lease = 60s**。
- **心跳间隔（heartbeat）** ≤ lease/3 = **20s**，取 **10–15s**（后台定时刷，与 LLM 调用解耦）。
- **单步超时（Start-To-Close）**：单题单独设一个**执行超时**（例如 90s × 外层 3 次 = 但用绝对 deadline 兜底），超过就判这题失败（`_run_pipeline` 里已有的 `except` 接住），**不触发租约回收**。

算式：
```
lease = 60s
heartbeat_interval = lease / 3 = 20s（取 15s，留 4 次漏检容忍）
step_timeout = 单题绝对 deadline（例如 540s，即 9 分钟，作为一题的硬上限，而非整卡）
reconcile_period = lease 同量级 = 30–60s
```

这样"崩溃后多久恢复" = lease + 一个 reconcile 周期 ≈ **60s + 30s ≈ 90s**，而不是 90 分钟。

### 关停 grace（`timeout-graceful-shutdown`）

不该等最坏单步（90 分钟），而该：**先取消在途生成**（让它们走 `CancelledError` → 显式交还租约），再给 **grace = 一次 `_fail_quietly` 写库的时间 ≈ 5–10s**。前提是把 `except Exception` 改成 `except (Exception, asyncio.CancelledError)` 或单独接 `CancelledError` 交还租约（对应 §4 额外风险 1）。

---

## 8. 一句话总结

方案的四层骨架是对的，I2 和 slot 唯一约束是本次最该做的两件事。但你高估了两处「已解决」：**finish/计数写没有带状态条件**（状态撒谎的根没堵），**产物行没有带租约条件写**（fencing 等价性不成立）。这两处不补，你的方案在"旧持有者恢复写脏题行"和"卡被判 interrupted 后计数照写"两个具体场景下仍然会坏。补法都是同一行 SQL 的改动，不引入任何新组件。
