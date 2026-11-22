# 两个 Agent 工作流的组织方式：DSH 与 pi

> 调研对象：**DSH**（DeepSeek Harness，本机 Electron 包 `@deepseek-ai/dsh-desktop-runtime@0.2.2-rc.5`，`app.asar` 构建于 2026-11-18）与 **pi**（`earendil-works/pi`，`main` 提交 `9c4652688590abb836b40ebd1e4725ecf9a7c7d1`，2026-11-22；npm 包 `@earendil-works/pi-coding-agent`）。证据只用一手：本机 asar 内 TypeScript 源码、pi 官方仓库源码与 `packages/coding-agent/docs/`。

**证据口径**：`[源码]` = 读到的实现代码；`[官方文档]` = pi 仓库 docs；`[推断]` = 我基于代码结构的解释，非作者明示；`[未证实]` 见末节。凡未标注的结论，均为可直接在引用位置读到的事实。DSH 的 `app.asar` 是归档，行号来自按 asar header 偏移解出的同名文件（脚本仅读取，未改任何代码）。

---

## 对象一：DSH（本机源码）

源码位置：`E:\develop\dsh-desktop\resources\app.asar\dsh\node_modules\@deepseek-ai\…`，每个包同时发布 `src/*.ts` 与 `lib/*.js`，下文行号均指 `src`。主链路是三个包：`dsh-agent-loop`（循环与历史）、`dsh-tools`（工具调度）、`dsh-api-session-controller`（Web 会话与前端折叠）；上下文、子代理、提示词各由 `dsh-compaction*`、`dsh-subagent`、`dsh-system-prompt` 等旁路包补齐。

### 1.1 一轮对话的生命周期

| 环节 | 实现 | 位置 |
|---|---|---|
| 入口 | Web `session/prompt` → 组装 `UserMessage` → `agent.steer()` 或 `agent.followup()` | `dsh-api-session-controller/src/commands.ts:364-375` |
| 入队 | `followup`=`next-turn`，`steer`=`next-step`，`inject` 只排队不唤醒 | `dsh-agent-loop/src/agent.ts:171-190` |
| 起 driver | `wakeDriver()` 占相位 → `kick()` | `agent.ts:235-257` |
| 轮循环 | `while (await this.turn()) {}` | `agent.ts:274-287` |
| 一步 | `preStep`（claim inbox → 解析工具集 → 拼 prompt → 记录上下文）→ `step` | `agent.ts:289-323`、`441-616` |
| 请求模型 | `llm.stream(request)`，`for await` 逐 chunk | `agent.ts:496-503` |
| 回填 | 工具结果作为 `tool/result` 追加进 session，然后回到 `while(true)` 再请求 | `agent.ts:596-603`、`dsh-tools/src/batch.ts:252-269` |

关键结构：**每次请求的 messages 都是从 session log 重新推导**（`buildRequest` → `session.deriveMessages()`，`agent.ts:734`），不是内存里累积的数组。所以“历史”就是日志，“压缩”“恢复”“重放”都作用在同一份日志上。

终止条件（`turn/end.reason`）：

| 条件 | 位置 | 结束原因 |
|---|---|---|
| 助手消息里没有 tool-call | `agent.ts:592-593` | `completed` |
| 工具批量声明 `concludeTurn` | `agent.ts:603` | `completed` |
| 命中输出上限 | `agent.ts:590` | `max-tokens`（粘性：后续正常步不得降级，`379`） |
| 空消息的初始步（唤醒消息被移除） | `agent.ts:362-365` | `completed`，不花一次模型调用 |
| 用户/父级/销毁取消 | `agent.ts:408-414` | `aborted` |
| 其他错误 | `agent.ts:415-424` | `error` |
| inbox 还有 `next-step` 消息 | `agent.ts:401-406` | 不开新 turn，继续同一 turn 内下一步 |

`turn()` 结束且无待处理输入就返回 false；有 pending 则重置 abort controller 后返回 true，继续下一 turn（`agent.ts:433-438`）。**我 grep 了 `maxSteps/maxTurns/maxIterations`，`dsh-agent-loop` 与 `dsh-agent` 里没有硬性轮数上限**——只有 `maxTokens` 和 `maxParallelToolCalls` 两个旋钮（`dsh-agent-loop/src/index.ts:294-296`）。[源码]

### 1.2 流式事件如何建模

三层，职责不重叠：

| 层 | 类型 | 内容 | 位置 |
|---|---|---|---|
| 适配器原始流 | `StreamChunk` | `block-start` / `text-delta` / `reasoning-delta` / `tool-call-delta` / `block-end` / `usage` / `finish` | `dsh-llm/src/types.ts:496-508` |
| 进程内广播帧 | `AssistantStreamFrame` | `start` / `chunk` / `end`，带 `attemptId` + 单调 `revision` + 稠密 `index` | `dsh-agent/src/runtime-types.ts:155-188` |
| 客户端折叠 | `ClientAssistantStream` | 把瞬时帧折到 durable 事件窗口上 | `dsh-api-session-controller/src/client/sessions/assistant-stream.ts:44-221` |

一次 attempt 内同时做三件事：`accumulator` 记紧凑流（进 session）、`assembler` 拼完整 content block、`emit` 发帧（`dsh-agent-loop/src/assistant-stream.ts:60-71`）。终态顺序是**先持久化再广播**：`settle()` 先 `append` 拿到 `seq`，再发 `end{committed, seq}`；无法持久化时只发 `end{abandoned}`（`assistant-stream.ts:78-109`）。

排序与去重（前端）：

| 机制 | 做法 | 位置 |
|---|---|---|
| 跳号检测 | `frame.index !== attempt.nextIndex` → 整段 `rebaseline`，不做补丁 | `…/client/sessions/assistant-stream.ts:149`、`176` |
| 终态匹配 | `end.seq` 必须命中暂存的 settlement，否则 rebaseline | `…:182-194` |
| 去重 | `publishedSeqs` 集合，已发布 seq 不再发 | `…:182`、`211-219` |
| 排序 | 瞬时行用**分数 seq**：`cursor + 1 - 1/(n+1)`，保证排在 durable 光标之后 | `…:158` |
| 重连 | `replace(entries, baseline)` 用 compact 流重放出未完成 attempt | `…:58-101` |

[推断] 这套设计的意图是：宁可整体重取一次，也不让前端出现“半条消息 + 错序”的不可恢复状态；代价是每次都要求服务端能按 seq 重放窗口。

### 1.3 工具执行

| 问题 | 结论 | 位置 |
|---|---|---|
| 并行还是串行 | 按工具分类，**fail-closed**：只有 `isConcurrencySafe` 返回严格 `true` 才并行，未知/抛错/隐藏一律串行 | `dsh-tools/src/pipeline.ts:106-115` |
| 并发上限 | 默认 10，可配 `maxParallelToolCalls` | `dsh-agent-loop/src/constants.ts:6`、`index.ts:294-296` |
| 调度形态 | exclusive 调用是屏障；parallel 用滚动池；**结果与 policy 按模型顺序提交**（先完成的等前面的） | `dsh-tools/src/batch.ts:76-91`、`139-150` |
| 失败降级 | 工具抛错 → 包成 `isError` 的 tool result 回填给模型，不炸循环 | `pipeline.ts:285-292` |
| 调度器级失败 | 已开始的 drain 完，抛 `ToolBatchExecutionError`，step 先补记已产出的结果再上报 | `batch.ts:93-95`、`agent.ts:380-390` |
| 取消 | 未开始的调用补一条合成结果 `aborted before dispatch`，让 replay 的 call/result 仍然配对 | `batch.ts:225-230`、`271-280` |
| 超时 | 工具自己声明 `timeoutMs`，协作式 deadline；只有**自家** timer 赢了才替换成 `TOOL_TIMEOUT`，否则按上游取消处理 | `dsh-tool-call-timeout-policy/src/index.ts:55-81` |
| 轮数限制 | 无（见 1.1）；请求级重试走 `agent/request-error` 瀑布 | `agent.ts:554-568` |

### 1.4 子代理

| 维度 | 做法 | 位置 |
|---|---|---|
| 派生 | 工具立即返回 `{kind:'activation', name}`，不阻塞父链；`isConcurrencySafe: true` 所以可一次并行起多个 | `dsh-tool-subagent/src/index.ts:261-273` |
| 上下文隔离 | 子代理有独立 session（持久化），父只把 `prompt` 交给它 | `dsh-subagent/README.md`（Summary 段） |
| 深度 | `maxDepth` 默认 1：允许直接子级，0 关闭 | `dsh-subagent/README.md:49` |
| 结果回主链 | **不通过 return**，而是把 settlement 消息投进父的 inbox：父空闲走 `queue`，父在跑走 `steer` | `dsh-subagent/src/manager.ts:1119-1134` |
| 收尾顺序 | 先释放资源 + 通知父，再发 `subagent/end` 生命周期，最后 resolve 结果 | `manager.ts:1102-1115` |

### 1.5 上下文管理

| 机制 | 参数/行为 | 位置 |
|---|---|---|
| 触发点 | `agent/pre-step` 瀑布里做压力检查（每步开始前） | `dsh-compaction-basic/src/index.ts:157-175` |
| 阈值 | `thresholdTokens = min(contextWindow*0.8, contextWindow - reservedCompletion - headroom)`；默认 `thresholdRatio=0.8`、`headroomTokens=65536` | `config.ts:20`、`75`、`191-198` |
| 保留 | 默认 `retainRatio=0.16`，从尾部留出保留区，切点由可压缩区间反推 | `config.ts:23`、`index.ts:354-365` |
| 两级压缩 | 先跑**模型无关**的工具结果裁剪，再重新计量；仍超阈值才走 LLM 摘要 | `index.ts:344-350` |
| 溢出兜底 | provider 报 `CONTEXT_WINDOW_EXCEEDED` 时，绕过阈值强制压一次并可重试 | `index.ts:213-257`、`302-308` |
| 长工具结果 | 超过 8192 字符裁成 head 4096 + `[... middle pruned ...]` + tail 1024 | `dsh-compaction-tool-result-pruner/src/config.ts:9-14` |
| 摘要请求 | 复用会话自身 system prompt/工具/前缀，避免打掉 provider KV cache | `index.ts:260-269`（注释） |
| 手动压缩 | `/compact` 走 `compactNow()`，以 maintenance 相位独占 agent | `index.ts:407-430` |

### 1.6 中断与恢复

| 场景 | 机制 | 位置 |
|---|---|---|
| 取消 | `cancel(cause)` 清 inbox（除非 `keepInbox`）→ abort 当前相位信号 | `dsh-agent-loop/src/agent.ts:192-202` |
| 已开始的流被中断 | 把已生成的块写成 `interrupted: true` 的 assistant 消息，而不是丢弃 | `agent.ts:508-525` |
| 崩溃后日志不平衡 | `interruptedTurnClosers()` 合成闭合事件补齐 turn/step | `dsh-session/src/repair.ts:209` |
| 持久化 | JSONL 追加；append resolve 即 durable；打开时截断 torn tail | `dsh-session-persistence-jsonl/src/storage.ts:187`、`49` |
| 会话恢复 | `SessionStartSource='resume'`，从持久化日志重建 | `dsh-agent/src/runtime-types.ts:152` |
| 断线续看 | 前端 `replace(entries, baseline)` 用 compact 流重建进行中的 attempt | `client/sessions/assistant-stream.ts:58-101` |

### 1.7 配置与提示词

| 组成 | 组织方式 | 位置 |
|---|---|---|
| system prompt | 注册式“有序 section”：`order` 升序 + 同名唯一，`persona-prefix`/`persona-suffix` 各有固定段名，可被 agent 作用域的同名 section 遮蔽 | `dsh-system-prompt/src/index.ts:52-60`、`188-200`、`254-256` |
| 运行时上下文 | 每次请求前刷新，作为独立 user message 追加（`runtime-context` 来源） | `dsh-agent-loop/src/agent.ts:452-483` |
| preset | 声明式组合“工具 + prompt section + skill”，一个进程可跑多套；已存在的 agent 保持原组合 | `dsh-agent-preset-registry/README.md:1-8` |
| skill | 常驻的只有 name+description 目录；正文按需 `get()` 加载 | `dsh-skill/src/index.ts:76-86`、`260-266` |
| 工具变更进历史 | 工具增删以 `developer/message` 的 `tool-addition`/`tool-removal` 块记录 | `agent.ts:698-711` |

---

## 对象二：pi

**身份核实**：`pi coding agent` 指 `badlogic/pi-mono`，现仓库已迁到 `earendil-works/pi`（`badlogic/pi-mono` 重定向到这里），作者 Mario Zechner（libGDX 作者）。旁证：本机 DSH 里有一个适配包 `@deepseek-ai/dsh-llm-pi-ai`，即以 `@earendil-works/pi-ai` 作为 provider 后端——两套生态有实际互操作。二手来源（VulDB、第三方 review）只用于定位，结论均取仓库源码与 `packages/coding-agent/docs/`。

结构：`pi-ai`（多 provider SDK）→ `pi-agent-core`（`packages/agent`，只管 loop）→ `pi-coding-agent`（会话、工具、四种运行模式）；上游另有 `apps/p2`（带 GUI 的新产品）。[源码 + 官方文档]

### 2.1 一轮对话的生命周期

| 环节 | 实现 | 位置 |
|---|---|---|
| 入口 | `agentLoop(prompts, context, config, signal, streamFn)` / `agentLoopContinue(...)`；coding-agent 的 `AgentSession.prompt()` 是 CLI/print/RPC/SDK 共用入口 | `packages/agent/src/agent-loop.ts:41-58`；`packages/coding-agent/src/core/agent-session.ts:2177` |
| 轮循环 | 双层：内层 `while (hasMoreToolCalls \|\| pendingMessages.length > 0)`，外层 `while (true)` 只处理 follow-up | `agent-loop.ts:188-192`、`311-323` |
| 请求 | `streamAssistantResponse()`：`transformContext` → `convertToLlm` → `streamFunction` | `agent-loop.ts:451-470` |
| 回填 | 每个 tool call 产一条 `toolResult` 消息压回 context，然后进下一轮内层循环 | `agent-loop.ts:272-292` |
| 结束 | `stopReason` 为 `error`/`aborted` 立即 `turn_end`+`agent_end`；无 tool call 且无排队消息则退出外层 | `agent-loop.ts:254-262`、`311-323` |

终止判据表：

| 条件 | 位置 | 结果 |
|---|---|---|
| 无 tool call、无 steering/follow-up | `agent-loop.ts:311-323` | 正常结束（`agent_end`） |
| `stopReason: "error" \| "aborted"` | `254-262` | 立刻结束本轮 run |
| `stopReason: "length"` | `275-281` | 不执行任何工具调用，全部合成失败结果 |
| 工具批 `terminate` 全为 true | `shouldTerminateToolBatch()` `agent-loop.ts:690` | 不再继续 |
| `finishTurn` 返回 `end` / `continue` | `299-323` | 宿主可强制收尾或补一轮 |
| 轮数上限 | 无 | `while(true)`，靠上述条件收敛 |

与 DSH 的差别：[推断] pi 把“是否继续”的裁量权外包给 `AgentLoopConfig`（`finishTurn`/`getFollowUpMessages`/`prepareNextTurn`），核心 loop 只保证 not-crash 的事件序列；DSH 则把回合语义写死在 `ReactLoopAgent` 里。

### 2.2 流式事件

| 层 | 类型 | 内容 | 位置 |
|---|---|---|---|
| Agent 事件 | `AgentEvent` | `agent_start`/`agent_end`、`turn_start`/`turn_end`、`message_start`/`message_update`/`message_end`、`tool_execution_start`/`update`/`end` | `packages/agent/src/types.ts:528-546` |
| 模型增量 | `AssistantMessageEvent` | `text_*` / `thinking_*` / `toolcall_*` 的 start/delta/end，全部挂 `message_update` | `agent-loop.ts:424-460`（switch 分支） |
| 工具增量 | `tool_execution_update` | 工具可多次回调 `partialResult` | `agent-loop.ts:781`（`emitToolExecutionUpdate`） |

与 DSH 最大的不同：pi 的事件**不带 revision/index**，靠 `EventStream` 的顺序消费；`message_update` 每次都带完整 partial message 快照，消费者自行整块替换。[源码] 消费面统一：interactive TUI、print、JSONL、RPC 复用同一事件流（`docs/how-pi-works.md:33-39`）。[官方文档]

### 2.3 工具执行

| 问题 | 结论 | 位置 |
|---|---|---|
| 串行还是并行 | 默认并行；**任一调用所属工具 `executionMode === 'sequential'`，或 config 指定 sequential，整批转串行** | `agent-loop.ts:526-532` |
| 并发上限 | 未见上限：`Promise.all` 全开 | `agent-loop.ts:592-654` |
| 顺序 | 并行结果按**原始调用顺序**回填 messages | `agent-loop.ts:645-654` |
| 失败 | 工具抛错/参数校验失败/被 `beforeToolCall` 拦截 → `isError` 的 toolResult，从不 reject | `prepareToolCall()`、`executePreparedToolCall()` |
| 截断保护 | `length` 结束的批次全部失败，理由写明“参数可能被截断，请重发” | `agent-loop.ts:573-601` |
| 超时 | loop 不管；由工具自己实现（bash 的 `timeoutMs` 上限 2^31-1 ms） | `packages/coding-agent/src/core/tools/bash.ts:21-34` |
| 输出裁剪 | bash 输出截到最后 N 行 / KB，被截时把全文落临时文件并回路径 | `bash.ts:19`、`283`、`367-374` |
| 轮数限制 | 无 | — |

### 2.4 子代理

| 结论 | 证据 |
|---|---|
| 核心**不带**子代理：README 明说 “skips features like sub-agents and plan mode” | `README.md`（Packages 上一段） |
| 子代理以**示例扩展**形式存在：`examples/extensions/subagent/`（含 planner/reviewer/scout/worker 四个 agent md） | 仓库树 `packages/coding-agent/examples/extensions/subagent/*` |
| 另有产品侧实现：`apps/p2/plugins/subagents/`（工具、活动视图、SQLite 存储、子代理契约） | 仓库树 `apps/p2/plugins/subagents/*` |

[推断] 因此 pi 的“子代理”不是链路内核的一部分，而是“扩展能注册工具”这一能力的用法示例；上下文隔离与结果回传方式取决于各扩展自身，官方没有统一契约。

### 2.5 上下文管理

| 机制 | 参数/行为 | 位置 |
|---|---|---|
| 触发公式 | `contextTokens > contextWindow - reserveTokens`，`reserveTokens` 默认 16384 | `docs/compaction.md:29-35` |
| 检查时机 | 工具结果落地后、下次助手请求前（`prepareNextTurn`）；每次新 prompt 前；run 结束后做溢出恢复 | `docs/compaction.md:37` |
| 保留长度 | 从后往前累计到 `keepRecentTokens`（默认 20k）确定切点 | `docs/compaction.md:45` |
| 产物 | 追加一条 `CompactionEntry`（summary + `firstKeptEntryId`），**原始 entry 仍留在会话树里** | `docs/compaction.md:48`、`docs/how-pi-works.md:31` |
| 重复压缩 | 从上次的 `firstKeptEntryId` 起算，避免“保留区被跳过” | `docs/compaction.md:83` |
| 分支摘要 | `/tree` 切分支时单独做 branch summarization | `docs/compaction.md:16-23` |
| 溢出/长度恢复 | 一次 compact-and-retry；失败则保留 omission 编辑、不重试 | `docs/compaction.md:85-98` |

### 2.6 中断与恢复

| 场景 | 机制 | 位置 |
|---|---|---|
| 中止 | `abort()` 停当前 run，**把排队消息退回编辑器** | `docs/how-pi-works.md:13`；`agent-session.ts:2616-2624` |
| 会话持久化 | 每会话一个 JSONL 文件，`~/.pi/agent/sessions/--<path>--/<ts>_<id>.jsonl`；entry 用 `id`/`parentId` 组成树，v3 为当前格式 | `docs/session-format.md`（File Location / Session Version 两段） |
| 恢复 | `/resume` 选会话；`--continue` 续最近；从旧 entry 继续会**在同一文件里开新分支** | `docs/session-format.md:3`（`id`/`parentId` 树）、`docs/how-pi-works.md:29` |
| 克隆/派生 | fork/clone 复制所选历史到新会话文件 | `docs/how-pi-works.md:29` |

### 2.7 配置与提示词

| 组成 | 组织方式 | 位置 |
|---|---|---|
| system prompt | 命名 section 的有序字典（`preamble` 无标签，其余包同名标签，便于后续增量更新）；工具列表/规则/上下文文件/skills 都是可注入项 | `packages/coding-agent/src/core/system-prompt.ts:54-60`、`7-45` |
| skills | 目录发现：含 `SKILL.md` 即 skill 根，不递归；frontmatter 校验 `description`（长度上限）；正文按需加载 | `src/core/skills.ts:164-215`、`117-123` |
| 上下文文件 | 项目 `AGENTS.md` 类文件在 trust 决策后加载 | `docs/how-pi-works.md:47-49` |
| 扩展 | TypeScript 模块，注册工具/命令/快捷键/provider/事件处理器/renderer | `docs/how-pi-works.md:43` |
| 分发 | skills / prompt templates / themes 打成 “Pi packages” 走 npm 或 git | `docs/how-pi-works.md:45`、`README.md` |
| 安全边界 | **没有内置权限系统**，工具用进程自身权限；要隔离得靠容器（官方给三种模式） | `README.md`（Permissions & Containerization） |

---

## 可迁移到本项目的模式

只写模式与代价，不写具体方案。排序按“投入产出比”由高到低。

| # | 模式 | 我们可借鉴的是什么 | 代价 |
|---|---|---|---|
| 1 | **先落库再广播**（DSH：`append` 拿到 seq 才发 `end`） | 前端每条终态都有 durable 依据；重连时只需按 seq 对齐，不用猜哪些已保存 | 首字/收尾延迟增加一次写盘；需要日志有单调 seq |
| 2 | **稠密索引 + 重基线**（DSH：跳号即 `rebaseline`，不修补） | 断线、丢帧、慢客户端只有两种状态：完整或整段重取，避免错序/重复的中间态 | 服务端必须支持按 seq 重放窗口；一次坏帧的恢复成本是整段 |
| 3 | **工具并发 fail-closed**（默认串行，显式声明才并行）+ 结果按模型顺序回填 | 工具可以安全并行，模型看到的顺序仍确定 | 每个工具要维护“是否并发安全”的声明与测试；并行结果要缓存到整批结束 |
| 4 | **两级压缩**：先模型无关裁剪，再 LLM 摘要；阈值触发 + 溢出兜底 | 便宜的降上下文手段先跑，摘要这种“贵且慢”的只在必要时发生 | 两套逻辑 + 两套测试；裁剪会永久丢失中段信息（不可逆） |
| 5 | **子代理投递式回主链**（结果作为消息注入，而不是阻塞等待） | 主链不被长任务卡住，用户可继续对话 | 主链必须处理异步注入的顺序与去重；否则会出现“答非所问的插入” |
| 6 | **取消也要产出合法历史**（DSH：中断块 + 合成 aborted 结果 + crash closer） | 任何时刻杀掉进程，重放都能得到一个平衡的 call/result 序列 | 每条终止路径都要写恢复逻辑，测试量显著上升 |
| 7 | **协作式工具超时**（工具收 signal，超时由外层映射错误码） | 不会强杀有副作用的工具，也不会误报上游取消 | 工具必须真的响应 signal，否则超时只是装饰 |
| 8 | **prompt 分段 + skill 正文按需加载**（两边一致：只常驻 name/description） | 上下文成本低，链路可换（preset/package） | 要做目录、版本、权限与失效；正文加载失败要有降级 |
| 9 | **可替换的“是否继续”钩子**（pi：`finishTurn`/`getFollowUpMessages`/`prepareNextTurn`） | 学习助手可以有自己的一套“该不该再问一轮”的策略，而不改 loop | 钩子是并发的错误来源，需要明确契约（能否抛错、能否改 model） |

**对照速览**

| 维度 | DSH | pi |
|---|---|---|
| 循环归属 | 自带 `ReactLoopAgent`，回合语义内建 | `packages/agent` 只管事件序列，策略外包给 config |
| 历史真相 | 单一 session log，请求每次重推 | 会话树（`id`/`parentId`）的活跃分支 |
| 事件流 | 有 revision/index + 持久化 seq，可重基线 | 有序 `EventStream`，partial message 快照 |
| 并发 | 有上限（默认 10）、按模型顺序提交 | 无上限 `Promise.all`，按调用顺序回填 |
| 压缩 | 阈值 + 溢出 + 模型无关裁剪 | 阈值 + 溢出 + 分支摘要 |
| 子代理 | 内核能力，投递式回传，depth 默认 1 | 无内核能力，靠扩展/产品侧实现 |
| 权限 | 沙箱与审批是一等公民（另有专门包） | 明确“没有内置权限系统” |

---

## 未证实 / 没找到

| # | 项 | 状态 |
|---|---|---|
| 1 | DSH 是否存在“全局最大轮数/步数”硬限制 | **没找到**。`dsh-agent-loop`、`dsh-agent` 内无 `maxSteps` 一类字段；不敢断言“绝不会无限循环”，只能说不靠这个兜底 |
| 2 | DSH 前端 React 组件如何消费 fold 之后的事件 | **只读到 fold 层**（`client/sessions/assistant-stream.ts`），未逐行读 UI 渲染组件 |
| 3 | DSH 压缩摘要的 prompt 具体内容 | 未读 `dsh-compaction-basic/src/summarizer.ts` 全文，只确认了调用路径与 KV cache 复用意图 |
| 4 | pi 并行工具是否真有并发上限 | **未证实**：`agent-loop.ts` 里是 `Promise.all` 全开，未见上限常量；不排除上层 SDK/TUI 另有约束 |
| 5 | pi 是否支持 Web/远程“断线续看” | **未证实**：docs 只讲本地会话文件与 `/resume`，没有远程重连契约 |
| 6 | pi 的 `apps/p2` 子代理实现细节 | 只从仓库树确认了目录与文件职责名（`tools.ts`/`contract.ts`/`subagents.sqlite`），未读实现 |
| 7 | pi 示例扩展 `examples/extensions/subagent` 的回传与隔离方式 | 只确认文件存在（含 agents/prompts），未读 `index.ts` |
| 8 | 两边的真实成本/延迟数据 | **无一手数据**，本文所有“代价”均为结构推断（标 `[推断]`） |
