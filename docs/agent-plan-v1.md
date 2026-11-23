# agent-plan-v1：裁决与唯一可执行方案

> **历史方案（2026-11-21）**：P0–P2 已按 ADR-002 实现，本文保留当时排期与裁决依据，不再作为待办清单；当前见 [STATUS.md](STATUS.md) 与 [ROADMAP.md](ROADMAP.md)。

> **先花 3 天做可靠性骨架（失败轮留痕 + seq/last_seq + 超时），再用 5 天修证据链；D13（第 3 周周五）可上简历。** 可上简历的判据是三个库里的数：6 用例 ×3 轮 18/18 通过、"材料明写却答没有" = 0、首字 P50/P90（取自 `generation_runs`）。

## 1. 最终链路与生成可靠性设计

### 1.1 一轮只有三条出路

```
prepare → learner.learn → graph.astream → 编码前注入 seq → 成功: write_turn(单事务)+run → done
                                                        ↘ 失败(非取消): 失败写路径(单事务)+run → error 帧(带 code/seq)
                                                        ↘ 取消: 生成器 close，0 行（现状不变）
```

- 取消 = 0 行由「写在 `async for` 之后」保证，别挪进 finally（`services/chat_service.py:820-822`、`:876-888`；已实测 `docs/e2e-baseline.md:70-78`）。
- 失败路径 = 新增 `except Exception` 包住同一个 `async for`；`CancelledError` 在 py3.8+ 不继承 `Exception`，两条路天然分流，不需要判断标志位。
- 超时用 `asyncio.timeout`：内部 task 抛 `CancelledError`、外层拿到 `TimeoutError`（`Exception` 子类）→ 自动落进失败路径，不会误判成取消。这是「取消/失败」不互相污染的机制依据。

### 1.2 新增两样东西（migration 008，一个迁移两件事）

```sql
ALTER TABLE messages ADD COLUMN status varchar(16) NOT NULL DEFAULT 'ok';  -- ok | failed
ALTER TABLE messages ADD COLUMN error_code varchar(32);                     -- upstream_5xx|timeout_chunk|timeout_total|...
CREATE TABLE generation_runs (
  id uuid PRIMARY KEY, conversation_id uuid NOT NULL, message_id uuid UNIQUE,
  status varchar(16) NOT NULL,               -- completed | failed（无 running）
  error_code varchar(32), attempt_no int NOT NULL,
  first_token_ms int, total_ms int, frame_count int, created_at timestamp NOT NULL);
```

- **runs 只写终态，从不预写 running**：没有 running 行就没有「重启后永远活着的假行」，因此不需要心跳、不需要 60s 扫描器、不需要启动恢复。这是砍掉 B 那 4.5 天的关键（见 §5-1）。
- `messages.status` 改动 5 处：`load_messages` 的 SELECT（`chat_service.py:202-211`）、ORM 模型（`storage/models.py:189-210`，create_all 路径要同步）、`MessageItem`（`api/chat.py:124-133`）、前端类型（`types/index.ts:34-48` 与 `:54`）、以及**组装 prompt 时必须过滤 failed**（`chat_service.py:775-784`）——不过滤就会把「生成失败」文案当成自己上一版回答喂回模型。
- runs 的用途只有三个可查数字：失败率、首字 P50/P90、attempts 分布。它同时解决 `docs/agent-audit.md:113` 自认的「单次样本」问题。

### 1.3 持久化状态只有 3 个

| 状态 | DB 里 | 写入点 |
|---|---|---|
| completed | 会话 + user 行 + assistant 行(ok) + run(completed) | `write_turn`（`chat_service.py:338-443`） |
| failed（**仅该提问还没有任何回答时**） | user 行 + assistant 行(status=failed，content ≤200 字，error_code) + run(failed) | 新增 `write_failed_turn`，与成功路径同事务形态 |
| 重新生成失败 | **不动 messages**，只写 run(failed) | 同上，条件分支 |
| 取消 | 无 | 无 |

对 C 的「重启怎么判活」：v1 **没有活体状态可判**。单机、请求内生成，进程死 = 连接断 = 用户点一次重试；running/心跳的唯一收益是 job 化后才存在的「续看」，那 2 天+ 留给触发条件（§2 P6）。

「重新生成失败不写 messages」是必须的一条：ADR 已承诺重新生成失败/取消时旧回答原样保留（`ROADMAP.md:96`），前端失败也会 restore 回旧回答（`stores/chat.ts:611-613`）；若此时用 failed 行覆盖旧回答，界面与库会互相打脸。

### 1.4 seq：现在加，并且必须带末帧总数

- 注入点唯一：`_sse_frames`（`api/chat.py:319-331`）在 `_frame` 编码前给每帧加 `seq`（从 1 递增）；`events.py` 的构造器保持纯函数，245 条测试不用改（现状 token 帧无序号：`agent/events.py:100-102`；`ROADMAP.md:101` 正是拿「帧无 seq」否掉 job 化）。
- `done` 额外带 `last_seq`（= 自己的 seq，`agent/events.py:105-121`）。**只查跳号查不到尾部丢帧**——这是 A（只加 seq + 跳号提示）和 B（只统一注入）共同漏掉的一半，补上才能说「不完整」是可信判断。
- 前端单点校验：`dispatch` 前后比 `seq` 与期望值（`frontend/src/api/chat.ts:131-151`），跳号 → `interrupted=true` + 「本次回答不完整，可重试」，不拼错位文本。
- 不做回放：多 worker 下进程内帧列表不成立（`agent-design-review.md:199`），落盘回放要新表 + 清理策略，0 用户价值。

### 1.5 重试与超时：三处数字，两处机制

- 重试放在 **LLM 调用粒度**而不是整流重跑：`ChatClient.text()/json()`（`backend/llm/chat.py:77`、`:115`）对连接错误 / 429 / 5xx 重试 2 次（1s、3s+抖动）；`stream()`（`:86-113`）不重试——它一产出 token 就没有「尚未出 token」这个前提，重试会让用户看到重复文本。文本调用全部发生在 compose 之前，所以 B 的「出过 token 不重试」在结构上成立，不需要运行时标志。
- 超时：单 chunk 60s、首 token 60s（就是第一次 `__anext__`，同一机制）、整轮 180s；用 `asyncio.wait_for(agen.__anext__(), 60)` 手工迭代 + `asyncio.timeout(180)` 包整轮。
- **不采用 A 的「首字超 15s 立即报错」**：现状首字 28.8–40.9s（`agent-audit.md:40`），15s 硬熔断会让 Phase 1 的请求 100% 走失败路径。15s 是 P2 的验收目标（`agent-design-review.md:247` 也要求先写数字），达标后再把熔断收到 20s。

### 1.6 取消 / 失败 / 不完整：三行互不矛盾

| 触发 | 历史里有什么 | 用户能做什么 |
|---|---|---|
| 用户点停止 / 关页 / 断网 | **0 行**，会话都不建（`chat_service.py:710-717`） | 只能重新提问；提问文本只留在前端本地气泡 |
| 服务端失败：上游 4xx/5xx、异常、单 chunk 60s、整轮 180s（`error_code` 区分） | 新提问：user 行 + assistant 行 `status=failed`；重新生成失败：只剩 run(failed)，旧回答不动 | 点「重试」→ regenerate，**替换失败行**，不新增提问 |
| 已完成但帧不完整（seq 跳号 / 无 done） | 一条正常 completed 轮 | 「本次显示不完整」+ 可重新生成（替换，不叠加） |

**失败为什么必须写进历史（最关键裁决）**：`_regenerate_context` 用「库里最后一条 user 消息」当提问（`chat_service.py:745-772`），`write_turn(replace_last_assistant=True)` 删「库里最后一条 assistant」（`:403-412`）。若失败不写，库里末尾是 `[Q(n-1), A(n-1)]` → 用户点重试会把**上一题**再跑一遍，并**删掉一条正确答案**。前端也过不去：`regenerate()` 要求末尾是 assistant 气泡、从本地取提问（`stores/chat.ts:660-702`），新会话失败时连 `conversation_id` 都没有（`chat_service.py:710-717` 只生成不落库）→ B 的「只发 error 帧、重试复用 regenerate」在前后端两处都断。写失败轮之后，重试的提问就是那条 user 行、替换的就是那条 failed 行，**提问来源仍只有一处定义**，两个端点、regenerate、前端都自洽。

## 2. 分阶段计划（工作日粒度，验收全是数字）

| 阶段 | 天 | 做什么 | 验收 |
|---|---|---|---|
| P0 度量 | D1 上午 | 读回 usage 分片（`llm/chat.py:105-108` 现在直接 `continue` 丢掉），逐跳记录 prompt/completion tokens | 6 用例各 1 轮，token 计数为 null 的调用 = 0 |
| P1 可靠性骨架 | D1 下午–D3 | 008 迁移、复用 `write_turn(status=failed, error_code=…)` 写失败行（不另起方法）、seq + last_seq、超时三数、text/json 重试、前端失败气泡+重试+跳号提示 | 新增 ≥12 条测试，245 → ≥257 全绿；人为断网 1 次 → 0 行；上游 500 一次 → 1 行 failed，重试成功后 messages 行数**不变**；注入跳号 → 前端置 interrupted |
| P2 证据链（ADR-002） | D4–D8 | 删 `extract_kp`/`select_tools`、证据直送 compose、编号目录前置、三态显式（未检索到/未装入/未覆盖） | 6 用例 ×3 轮 = 18 次：通过 18/18；「明写却答没有」3 → 0；事实点 5/9 → 9/9；首字 P50 ≤15s、P90 ≤20s、整轮 P50 ≤45s（取自 runs）；6 个反例违规 0（`agent-design-review.md:238-245`） |
| P3 外壳 | D9–D10 | 失败气泡样式、取消文案、断流提示；回归取消与重新生成 | 前端 229 → ≥240 条；取消/失败重试/断流 3 场景手测各 1 次通过 |
| P4 可复现 | D11 | Docker build + compose + CI 四命令（`ROADMAP.md:25`） | `docker compose up` 冷启动 ≤90s 且 `/api/health` 200；CI 四条命令全绿 |
| P5 数字固化 | D12–D13 | 18 次复跑、kill 重启逐字一致、4 worker 20 并发 | 重启后 4/4 条消息逐字一致；20 并发 5xx = 0；失败率与首字数字写进 README |
| P6 job 化（可选） | D14+ | 触发条件：有人要「关页后继续生成」，或整轮 180s 上限成为常态 | 不在本次范围 |

**可上简历判定点 = D13。** A 的 8 周表把首字优化单列 W4–5，是重复计算：删 `extract_kp`/`select_tools` 本身少两跳串行 LLM，「既治根又提速」是同一笔（`agent-design-review.md:257`）。

## 3. 明确不做（逐条一句）

| 不做 | 理由 | 来源 |
|---|---|---|
| 子代理 / 多 agent 协作 | 8 节点串行已 40s，加代理不降首字，只加不确定性 | A |
| map-reduce | 打破「一轮一次调用」的可靠性前提，首字随资料量增长 | A / B |
| 五态 + 心跳 + 60s 扫描 interrupted | 没有 running 行就没有「假活」可判，重启后的成本是用户点一次重试 | 否掉 B |
| 帧落盘 / 续看回放 | 多 worker 下进程内回放不成立，落盘回放要新表 + 清理策略 | A / B |
| job 化 / Celery / 队列 | 单机、整轮在 180s 硬上限内结束；它的价值是「能答为什么不做」 | A（C 的三个追问改为反问回答） |
| LangGraph checkpointer | 8 节点一口气跑完，没有中断点，触发条件未到 | A / B |
| 稠密索引 / 跳号即重基线 | 重基线会掩盖丢帧根因；seq 只用于判「不完整」 | B |
| 两级压缩 / 摘要失效处理 | 6000 token 预算 + 至少 4 条已够用，多一次 LLM 调用 | B |
| 工具 fail-closed | P2 直接删工具相位，没有工具可 fail | B |
| 会话树 / 分支对话 | 非主链路，DB 与前端都要改 | B |
| 高可用 / 多活 / 并发承诺 | 单机作品集，写出来就是编造 | C |
| 取消也留痕 | ADR 已定「取消不留痕」，与参考产品一致 | A / B / C |
| 日志修补 / latch 类补丁 | 不解决「失败后能不能继续」，只把日志变好看 | A |

## 4. 简历三条（问题 → 机制 → 数字，空位标明测什么）

1. **回答不住在证据上**：6 个固定用例只有 3/6 通过，「材料明写却答没有」出现 3 次 → 证据直送 compose（删 `extract_kp`/`select_tools` 两跳）+ 编号目录前置 + 三态显式（未检索到/未装入/未覆盖）→ 通过 **__/6**（测：18 次运行取 3 次多数，人工按事实点判定）、事实点 **__/9**（测：同一判定表逐条勾）、「明写却答没有」**__ 次**（测：只统计 Q1/Q3/Q6 同类问法）。
2. **失败即消失、丢帧不可察觉**：整轮单事务落库让取消 0 行，失败单事务写 user + failed 行，重试替换该行不新增提问；每帧 seq + `done.last_seq` 使「不完整」可判定 → 失败后重试成功率 **__%**（测：人为制造 10 次上游失败后点重试）、取消后残留行 **__**（测：10 次断连后查 messages，期望 0）、首字 **P50 __s / P90 __s**（测：18 次 runs 聚合）。
3. **单机可复现、可回归**：migration 008 + Docker compose + CI 四命令 → 冷启动 **__s**（测：`docker compose up` 到 health 200）、测试 **__ 条**（测：pytest 总数，现状 245）、4 worker 20 并发 5xx **__ 次**（测：`ab`/脚本 20 并发）、重启后逐字一致 **__/4**（测：kill 前后 diff 正文）。

## 5. 遗留分歧（未裁决，附倾向）

1. **runs 表的 attempts 口径**：同一提问重试 3 次是 3 行还是一次累计。倾向按 `message_id` 一行 + `attempt_no` 递增；job 化后改成按 run 累计。
2. **失败行 content 写多细**：写上游原文利于排查，但会把网关报文渲染给用户。倾向 content ≤200 字中文文案，原文只进日志和 `error_code`。
3. **首字 15s 是否现实**：删两跳后我估 20–25s（未测）。倾向 P2 达标线先按「不高于改前 28.8s 的 60% = 17.3s」（`agent-design-review.md:247`），测出来再定，但不在开工前放宽。
4. **seq 跳号是否自动重取整段**：倾向不自动——一轮 40s，自动重取等于让用户再等一次；只提示 + 给重试按钮。
