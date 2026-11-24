# Hermes Agent 的「越用越懂你」是怎么实现的

> 调研对象：Nous Research 的 **Hermes Agent**（`hermes-agent.nousresearch.com`）与其可选记忆后端 **Honcho**（Plastic Labs）。
> 调研时间：2026-11-18。方法：官方文档站 + GitHub `main` 分支源码 + Honcho 官方文档/插件源码；中文博客只用于定位线索，不作为结论依据。
> 证据标签：**【文档】**= 厂商官方文档；**【源码】**= 仓库源码（行号按抓取时 `main` 分支）；**【厂商博客】**= Plastic Labs / Nous 自家博客与评测页；**【二手】**= 第三方文章；**【未证实】**= 找不到一手来源。

---

## 结论摘要

1. 「越用越懂你」不是一个机制，而是**两条可各自独立成立的路径**：默认安装里的「内置文件记忆 + 回合结束后台复盘 + 技能沉淀」，以及**可选安装**的 Honcho（服务端自动用户建模）。
2. 默认安装**没有 Honcho**：Honcho 已从内置改为插件目录安装，内置的 `MEMORY.md` / `USER.md` 才是永远在跑的那套。【文档】
3. 信号几乎全部来自**对话文本里的显式纠正**（“太长了”“别这样”“以后都用 X”），系统明确禁止从话题、语气、工具使用反推用户特质；官方核心**未发现**点赞/点踩、重试、复制、停留这类行为埋点。
4. 存的东西分两种形态：内置是**自由文本条目**（`§` 分隔，两个文件合计 3575 字符上限）；Honcho 是**逻辑结构化的 representation**（premise → deductive conclusion、inductive conclusion、contradiction、summary、peer card），服务端 Postgres + 向量集合。
5. 更新时机：内置在**每轮结束后**由另起的 agent fork 复盘，默认**每 10 个用户回合**一次；Honcho 是**写消息即落库、后台异步推理**，每 50 条新结论 / 8 小时冷却 / 60 分钟空闲才做一次 dreamer 合并。
6. 用回去：内置把全文作为**冻结快照**注入 system prompt（会话内不再变，保 prefix cache）；Honcho 注入**user message**，分「基础层 + 辩证补充层」，按 `contextTokens` 截断（默认不设上限）。
7. 冲突处理：内置**没有置信度、没有衰减、没有版本回滚**，靠模型自己 `patch`/`remove`、用户审批、`journey` 手动增删；Honcho 有 dreamer 的「删旧建新 / 消解矛盾 / 按证据数给 confidence」，但删除是永久且不可恢复的。
8. 真正决定「懂不懂你」的不是 Honcho 的“辩证”叙事，而是**把学习放到回合之外、并且让模型自己决定写什么**这套工程选择；Honcho 只是把这套选择做得更重、更自动。

---

## 0. 调研边界：先确认哪个才是「起作用的那一层」

Hermes 官方对记忆的描述有两个容易混淆的层级：

- **内置记忆（built-in memory）**：两个 Markdown 文件 + 一个 `memory` 工具，永远可用。
- **外部记忆提供方（memory provider）**：同一时间只能启用一个，Honcho 只是其中之一，另有 Mem0、OpenViking、Hindsight 等。

> "Only **one** external provider can be active at a time — the built-in memory is always active alongside it."
> 【中文】外部提供方同时只能启用一个，且内置记忆始终并行工作。
> —— [Memory Providers](https://hermes-agent.nousresearch.com/docs/user-guide/features/memory-providers)

> "Honcho is maintained by Plastic Labs and installed from the plugin catalog rather than bundled with Hermes. It is the same provider that used to ship in-tree."
> 【中文】Honcho 由 Plastic Labs 维护，改为从插件目录安装，不再随 Hermes 打包；它与当年内置的提供方是同一个。
> —— [Memory Providers · Honcho](https://hermes-agent.nousresearch.com/docs/user-guide/features/memory-providers#honcho)

**所以「Hermes 靠 Honcho 才越用越懂你」是错的**：默认安装没有 Honcho，内置闭环照样运行；装上 Honcho 之后多出来的是服务端自动抽取、跨会话用户建模、矛盾消解这些能力。本报告因此把两条路径分开写，再在第 6 节单独拆 Honcho。

---

## 1. 信号：它靠什么判断用户偏好与体验

### 1.1 内置闭环：只认对话里说出口的纠正

后台复盘用的提示词把“什么算信号”写得非常具体，第一条就是格式/语气/啰嗦程度的纠正：

> "User corrected your style, tone, format, legibility, or verbosity. Frustration signals like 'stop doing X', 'this is too verbose', 'don't format like this', 'why are you explaining', 'just give me the answer', 'you always do Y and I hate it', or an explicit 'remember this' are FIRST-CLASS skill signals, not just memory signals."
> 【中文】用户纠正了风格、语气、格式、可读性或啰嗦程度——诸如“别这么做”“太啰嗦了”“别这样排版”“你解释这么多干嘛”“直接给答案”“你总是 Y，我烦透了”，以及明确的“记住这个”，都是一等一的信号（不只是记忆信号，也是技能信号）。
> —— [background_review.py#L541](https://github.com/NousResearch/hermes-agent/blob/main/agent/background_review.py#L541)

同一份提示词又反向禁止“猜”：

> "Save only facts GROUNDED in this conversation — a user message or tool result you can point to. Never infer the user's traits, skill level, role, mood or preferences from topic, tone or tools used, and never turn a one-off request into a standing preference … unless the user marked it general ('always', 'from now on', 'remember') or stated a standing like/dislike ('I hate X', 'stop doing Y')."
> 【中文】只保存能在这段对话里指出出处的事实；**绝不**从话题、语气或用了哪些工具去推断用户特质、水平、角色、情绪或偏好；也不要把一次性请求升级成长期偏好——除非用户明确说“总是/以后/记住”，或表达了长期好恶。
> —— [background_review.py#L459](https://github.com/NousResearch/hermes-agent/blob/main/agent/background_review.py#L459)

这条设计约束很关键：它承认“从行为反推偏好”风险太高，宁可漏记也不要记错（"If unsure, leave it out — a wrong fact misleads every future session."）。

### 1.2 有没有点赞 / 重试 / 复制 / 停留？

在 Hermes 官方核心的文档与记忆相关源码里**没有**这些机制。反证来自插件目录：社区把「Telegram 表情回应」做成插件，说明核心本身不采集：

> "Lets the agent see the emoji reactions you leave on its Telegram messages: react 👍 or 👎 to a reply and the agent's next turn in that private chat starts with a short note naming the reaction and the message it followed."
> 【中文】让 agent 看到你在它 Telegram 消息上留的 emoji 反应：给某条回复点 👍/👎，它下一轮就会收到一条短注记，说明这个反应和它对应的那条消息。
> —— [plugin-catalog/reaction-feedback.yaml](https://github.com/NousResearch/hermes-agent/blob/main/plugin-catalog/reaction-feedback.yaml)

另一个 `thumbs-fix` 插件更进一步：点踩之后它会问一个问题、给出 skill diff、经你批准才改技能。这两个都是 **community tier**，不是核心能力。

结论：**显式反馈在 Hermes 里是“插件可扩展点”，不是产品默认路径**；重试/复制/停留这类隐式行为，在文档与源码里都没找到采集机制（见第 8 节）。

### 1.3 Honcho 的信号：消息本身，包括你写进去的“行为事件”

Honcho 不做 UI 层埋点，它的输入统一是 messages；但它允许把“用户动作”也当作消息写进去：

> "While they typically represent back-and-forth communication between peers, you can also use messages to ingest any information that provides context—emails, documents, files, user actions, system notifications, or rich media content."
> 【中文】消息通常表示 peer 之间的往来，但也可以用来灌入任何提供上下文的信息——邮件、文档、文件、**用户动作**、系统通知、富媒体。
> —— [Architecture](https://honcho.dev/docs/v3/documentation/core-concepts/architecture)

也就是说，“隐式行为信号”要靠**接入方自己**把事件写成消息；Honcho 本身不采集。

### 1.4 「用户没说，但系统自己记」——有，而且这是核心卖点

- Hermes 内置：后台复盘会主动保存用户没要求保存的东西（"The agent saves automatically — you don't need to ask."）。【文档：[Persistent Memory](https://hermes-agent.nousresearch.com/docs/user-guide/features/memory)】
- Honcho：从多条消息里推导用户没说出口的偏好：

> "Reasoning can surface insights never explicitly stated. If a user mentions they're saving for a house in one session and complains about subscription costs in another, Honcho can conclude they're budget-conscious without anyone saying it."
> 【中文】推理能挖出从未明说的洞见：一次会话里说在攒钱买房，另一次抱怨订阅费太贵，Honcho 可以推出“这个人对预算敏感”，尽管没人这么说过。
> —— [Peer Representations](https://honcho.dev/docs/v3/documentation/core-concepts/representation)

这条是 Honcho 与内置记忆最本质的差别：内置只能“记下说过的”，Honcho 试图“推出没说的”。

### 1.5 小结

| 信号类型 | 内置闭环 | Honcho | 一手依据 |
|---|---|---|---|
| 显式纠正（“太长了”） | 是，后台复盘识别 | 是，作为普通消息被 deriver 处理 | 源码/文档 |
| 显式“记住这个” | 是 | 是 | 源码/文档 |
| 点赞/点踩 | 否（仅社区插件） | 否 | 插件目录 |
| 重试/复制/停留 | 未找到 | 未找到（除非接入方写成消息） | 见 §8 |
| 从内容推导未说明的偏好 | 明确禁止 | 核心能力 | 两边文档 |

---

## 2. 存什么

### 2.1 内置：两个纯文本文件，没有结构、没有时间戳

> "Two files make up the agent's memory: **MEMORY.md** … 2,200 chars (~800 tokens) / **USER.md** … 1,375 chars (~500 tokens). Both are stored in `~/.hermes/memories/` and are injected into the system prompt as a frozen snapshot at session start. The agent manages its own memory via the `memory` tool — it can add, patch, or remove entries."
> 【中文】记忆由两个文件组成：MEMORY.md（agent 自己的笔记，2200 字符）与 USER.md（用户画像，1375 字符），都在 `~/.hermes/memories/`，会话开始时作为冻结快照注入 system prompt；agent 通过 `memory` 工具自己增、改、删。
> —— [Persistent Memory](https://hermes-agent.nousresearch.com/docs/user-guide/features/memory)

条目就是字符串，用 `§` 拼接：

> `ENTRY_DELIMITER = "\n§\n"`
> —— [memory_tool_store.py#L26](https://github.com/NousResearch/hermes-agent/blob/main/tools/memory_tool_store.py#L26)

**没有时间戳、没有置信度、没有来源、没有 TTL**——这一点从存储实现可以直接确认：读写路径只做「按分隔符拆/拼字符串」。

两个 target 的分工也被写进了工具描述：

> "WHEN: only for facts that apply to EVERY session regardless of task: who the user is, stable environment facts, standing conventions with no task home."
> 【中文】何时写：只写对每个会话、每种任务都成立的事实——用户是谁、稳定的环境事实、没有任务归属的长期约定。
> —— [memory_tool.py#L384](https://github.com/NousResearch/hermes-agent/blob/main/tools/memory_tool.py#L384)

任务性的经验（流程、坑、某类工作上的偏好）被明确赶去 **skill**，而不是记忆文件。

### 2.2 Honcho：representation 是四种工件的集合

> "A representation is the collection of reasoning Honcho has done about a peer over time."
> 【中文】representation 是 Honcho 随着时间对一个 peer 所做的全部推理的集合。
> —— [Peer Representations](https://honcho.dev/docs/v3/documentation/core-concepts/representation)

四类工件：

| 工件 | 形态 | 说明 |
|---|---|---|
| **Conclusions** | 结构化逻辑：explicit premise / deductive（premises→conclusion）/ inductive / contradiction | 有前提、可溯源；inductive 多条证据才成立 |
| **Summaries** | 文本 | 默认每 20 条消息短摘要、60 条长摘要 |
| **Peer card** | `list[str]`，**最多 40 条** | 姓名、职业、长期偏好、`INSTRUCTION:` 之类 |
| **Messages** | 原文 | 结论的底稿，可被检索回捞 |

推导结构长这样（官方给的 reasoning 输出示例）：

```json
{
  "explicit": [{ "content": "premise 1" }, ...],
  "deductive": [{ "premises": ["premise 1", "..."], "conclusion": "conclusion 1" }, ...]
}
```

> "Each new message refines conclusions, updates summaries, and keeps peer cards current—building a more accurate representation over time."
> 【中文】每来一条新消息都会细化结论、更新摘要、刷新 peer card，representation 因此越来越准。
> —— [Peer Representations](https://honcho.dev/docs/v3/documentation/core-concepts/representation)

存储：消息进 PostgreSQL，推理产物进向量集合：

> "When you create messages, they're immediately written to PostgreSQL and reasoning tasks are added to background queues. … These conclusions and insights get stored in vector collections for retrieval."
> 【中文】消息立即写入 PostgreSQL，推理任务进后台队列；结论与洞见存进向量集合供检索。
> —— [Architecture](https://honcho.dev/docs/v3/documentation/core-concepts/architecture)

### 2.3 谁负责写入

- **内置**：模型自己在对话中调 `memory` 工具写（前台），或后台复盘的 fork 调同一个工具写。没有外部服务。
- **Honcho**：三路人马
  1. **Deriver**（服务端后台）：每条消息到达时抽取 explicit/deductive 结论；
  2. **Dreamer**（服务端后台，周期性）：合并、消解矛盾、抽 inductive 结论、更新 peer card；
  3. **模型/用户显式写入**：`honcho_conclude` 工具、`set_card()` API。

> "the **Deriver** extracts explicit and deductive conclusions from incoming messages as they arrive, and the **Dreamer** periodically revisits stored conclusions to consolidate them and draw inductive conclusions across patterns spanning multiple messages."
> 【中文】Deriver 在消息到达时抽取显式与演绎结论；Dreamer 周期性回看已存结论，做整合与跨消息的归纳。
> —— [Honcho Reasoning](https://honcho.dev/docs/v3/documentation/core-concepts/reasoning)

### 2.4 小结

| 维度 | 内置 | Honcho |
|---|---|---|
| 形态 | 自由文本条目 | 逻辑结论 + 摘要 + 卡片 + 原文 |
| 位置 | `~/.hermes/memories/*.md` | 服务端 Postgres + 向量集合（云或自托管） |
| 写入者 | 模型自己调工具 | 服务端 deriver/dreamer 为主，模型可补充 |
| 结构化程度 | 无 | 有 premise/conclusion/confidence |
| 容量 | 3575 字符硬上限 | 结论可持续累积（文档未给总量上限），查询侧有 top_k / 预算 |

---

## 3. 什么时候更新

### 3.1 内置：回合结束后的后台复盘，默认每 10 轮一次

复盘不是每轮都跑，而是两个计数器：

> "Hermes runs its background memory/skill review on two counters: user turns since the last memory review (`memory.nudge_interval`) and tool-calling iterations since the last skill review (`skills.creation_nudge_interval`)."
> 【中文】后台记忆/技能复盘跑在两个计数器上：距上次记忆复盘的用户回合数、距上次技能复盘的工具调用轮数。
> —— [review_signals.py#L1](https://github.com/NousResearch/hermes-agent/blob/main/agent/review_signals.py#L1)

默认值在初始化代码里，**都是 10**：

```python
agent._memory_nudge_interval = 10                      # L1143
agent._memory_nudge_interval = int(mem_config.get("nudge_interval", 10))   # L1177
agent._skill_nudge_interval = 10                       # L1219
agent._skill_nudge_interval = int(_agent_cfg.get("skills", {}).get("creation_nudge_interval", 10))  # L1221
```

—— [agent_init.py#L1143](https://github.com/NousResearch/hermes-agent/blob/main/agent/agent_init.py#L1143)、[#L1219](https://github.com/NousResearch/hermes-agent/blob/main/agent/agent_init.py#L1219)

触发后是**另起一个 fork**（默认与主对话同模型、复用父会话 prompt cache）复读对话，写记忆/改技能；主对话不被触碰：

> "After a turn, the background self-improvement review may quietly save a memory or update a skill."
> 【中文】一轮结束后，后台自我改进复盘可能会悄悄存一条记忆或更新一个技能。
> —— [Persistent Memory](https://hermes-agent.nousresearch.com/docs/user-guide/features/memory)

关键副作用：**写入对当前会话不可见**。因为 system prompt 里的记忆是冻结快照：

> "The system prompt injection is captured once at session start and never changes mid-session. This is intentional — it preserves the LLM's prefix cache."
> 【中文】注入内容在会话开始时捕获一次，会话中途不变；这是有意为之，为了保住 LLM 的 prefix cache。
> —— [Persistent Memory](https://hermes-agent.nousresearch.com/docs/user-guide/features/memory)

所以「这轮说了偏好，下一轮就该生效」在 Hermes 内置路径里**不成立**，要等下一个会话。官方甚至专门写了一节解释“我让它记，它下个会话忘了”这个最常见的误解。

### 3.2 Honcho：写时立即落库，推理异步，合并批量

- **写入**：`add_messages` 立即返回，推理任务进队列；同一 peer 的推理按会话队列**保序**。
- **抽取**：deriver 随消息到达触发。
- **合并**：dreamer 需要同时满足三个条件，且要等空闲窗口：

> "1. **Document threshold**: At least 50 new conclusions have been created since the last dream for that peer representation. 2. **Minimum cooldown**: At least 8 hours have passed… 3. **Dreaming is enabled**…"
> 【中文】触发合并需同时满足：距上次 dream 新增 ≥50 条结论、距上次 ≥8 小时、开关打开；满足后还要等默认 60 分钟无新消息才真正执行。
> —— [Dreaming](https://honcho.dev/docs/v3/documentation/features/advanced/dreaming)

这是很典型的“**写便宜、想得贵、所以攒着批量想**”的取舍。

### 3.3 Hermes 的 Honcho 插件再叠一层节流

插件自己还有两个 cadence：

| 旋钮 | 默认 | 作用 |
|---|---|---|
| `contextCadence` | 1 | 每几轮刷新一次基础层（session summary + representation + peer card） |
| `dialecticCadence` | 2 | 每几轮发一次 `peer.chat()` 做辩证补充 |
| `dialecticDepth` | 1 | 每次辩证调用跑几趟（1–3 趟：主问 / 自审 / 调和） |
| `writeFrequency` | `async` | 消息何时刷给 Honcho：异步线程 / 每轮同步 / 会话结束批量 / 每 N 轮 |

—— [Honcho Memory](https://hermes-agent.nousresearch.com/docs/user-guide/features/honcho)

插件源码里 `sync_turn` 确实是「起线程、不阻塞当轮」：

```python
self._sync_thread = self._spawn_write(_sync, "honcho-sync", "Honcho sync_turn failed: %s")
```

—— [hermes-plugin-honcho/__init__.py#L897](https://github.com/plastic-labs/honcho/blob/main/hermes-plugin-honcho/__init__.py#L897)（`sync_turn` 定义处；`_spawn_write` 在 L976）

### 3.4 小结

| 时点 | 内置 | Honcho |
|---|---|---|
| 每轮 | 不写（只计数） | 消息异步写入 Honcho |
| 每 N 轮 | 记忆复盘（默认 10） | 基础层刷新（默认 1 轮）/ 辩证补充（默认 2 轮） |
| 会话结束 | 无额外动作 | 插件 flush 全部待写消息 |
| 周期性批量 | 无 | dreamer（≥50 结论 + 8h + 空闲 60min） |
| 会话内可见性 | 不可见（冻结快照） | 下一轮即可见（注入点不同） |

---

## 4. 怎么用回去：注入方式与 token 预算

### 4.1 内置：全文注入 + 硬上限 + 拒绝自动压缩

- 注入位置：**system prompt**，会话开始时一次性快照；条目全文进入，不做检索。
- 预算：**字符硬上限**（2200 / 1375）。超限不是静默丢弃，而是**报错并要求模型自己腾地方**：

> "Memory does **not** auto-compact: when a write would exceed the limit, the `memory` tool returns an error instead of silently dropping entries. The agent then makes room itself — consolidating or removing entries in the same turn before retrying."
> 【中文】记忆不会自动压缩：写入超限时工具直接报错，而不是静默丢条目；模型必须在同一轮里自己合并/删除来腾空间再重试。
> —— [Persistent Memory](https://hermes-agent.nousresearch.com/docs/user-guide/features/memory)

这是「用报错当反馈信号，逼模型做预算管理」的典型写法。代价是固定成本：每次请求都带约 1300 tokens。

- 兜底：超出两个文件的细节不进记忆，靠 `session_search`（SQLite FTS5）按需查原文：

> "Search queries return actual messages from the DB — no LLM summarization, no truncation."
> 【中文】检索直接返回数据库里的原始消息——不做 LLM 摘要、不截断。
> —— [Persistent Memory · Session Search](https://hermes-agent.nousresearch.com/docs/user-guide/features/memory)

### 4.2 Honcho：两层注入 + 预算截断 + 检索

Hermes 的 Honcho 插件把上下文拼成两层，**注入到 user message 而不是 system prompt**，同样是为了保 prefix cache：

> "Context is injected into the **user message** at API-call time (not the system prompt) to preserve prompt caching."
> 【中文】上下文在调用模型时注入 user message（不是 system prompt），以保住 prompt 缓存。
> —— [hermes-plugin-honcho README](https://github.com/plastic-labs/honcho/blob/main/hermes-plugin-honcho/README.md)

- **基础层**：会话摘要 + 用户 representation + 用户 peer card + AI 自我 representation + AI 身份卡
- **辩证层**：一次 `peer.chat()` 的合成结果，默认截断到 **600 字符**（`dialecticMaxChars`）
- 截断：`contextTokens` × 4 字符，按词边界；**该值默认是 `null`（不设上限）**

> "Both layers are joined, then truncated to fit `contextTokens` budget via `_truncate_to_budget` (tokens × 4 chars, word-boundary safe)."
> 【中文】两层拼接后按 `contextTokens` 预算截断（token×4 字符，按词边界）。
> —— 同上

Honcho 自身在 `context()` 里是 40/60 分配：

> "we allocate 40% of the token limit to the summary, and 60% to recent messages"
> 【中文】token 上限的 40% 给摘要、60% 给最近消息。
> —— [Get Session Context API](https://honcho.dev/docs/v3/api-reference/endpoint/sessions/get-session-context)

结论检索侧则有 `search_top_k`（1–100）、`search_max_distance`、`max_conclusions`（1–100）等参数——**相关性检索而非全量注入**。

### 4.3 失控风险对比

| 风险 | 内置 | Honcho |
|---|---|---|
| 记忆无限增长 | 不会：字符硬上限 | 会：文档未给结论总量上限，只限制单次查询条数 |
| 上下文被撑爆 | 不会：固定 ~1.3k tokens | 默认 `contextTokens=null`，靠外部安全天花板 |
| 检索噪声 | 不存在（全量注入） | 存在，用 top_k / distance 控制 |
| 成本特征 | 固定小成本 + 每次复盘一次 LLM | 写入便宜，推理与辩证调用是主要成本 |

对 Honcho 的兜底在 Hermes 侧，而不是 Honcho 侧：

> "External memory providers return their full prefetched context by default, up to a safety ceiling of 10× `hooks.output_spill.max_chars` (at least 100,000 characters)"
> 【中文】外部记忆提供方默认返回完整预取上下文，安全上限是 10 倍 spill 阈值（至少 10 万字符）。
> —— [Persistent Memory · External recall size](https://hermes-agent.nousresearch.com/docs/user-guide/features/memory)

也就是说，**默认配置下 Honcho 的注入是不设预算的，只有 10 万字符这个防爆闸**。这跟内置记忆的“斤斤计较”是两种完全不同的成本哲学。

---

## 5. 冲突与纠错

### 5.1 内置：没有置信度、没有衰减、没有版本

- 结构上就不可能：条目是无元数据的字符串，没有 timestamp / confidence / source。
- 覆盖规则：只有模型主动 `patch` 或 `remove`。写入前有安全检查（防注入/防外泄）：

> "Memory entries are scanned for injection and exfiltration patterns before being accepted, since they're injected into the system prompt."
> 【中文】记忆条目在写入前会扫描注入与外泄模式，因为它们会被注入 system prompt。
> —— [Persistent Memory](https://hermes-agent.nousresearch.com/docs/user-guide/features/memory)

- 人工纠错通道：
  - `write_approval: true` → 写记忆变成 staged，`/memory pending` 里逐条批准/拒绝（“这条关于我的假设是错的”的标准解法）；
  - `hermes journey` 时间线可以 `delete` / `edit` 任意记忆块；
  - 但**没有回滚到上一版**的能力——只有当前文件的增删改。

### 5.2 Honcho：dreamer 里才有真正的冲突消解

> "**Knowledge updates**: When the same fact has changed over time (e.g., 'works at Company A' followed later by 'works at Company B'), it deletes the outdated conclusion and creates a new one reflecting the current state."
> 【中文】知识更新：同一事实随时间变化（先“在 A 公司”，后“在 B 公司”）时，删掉过时结论、新建反映当前状态的结论。
> —— [Dreaming](https://honcho.dev/docs/v3/documentation/features/advanced/dreaming)

> "Inductive conclusions require evidence from at least two source conclusions… Each pattern is assigned a confidence level based on the number of supporting observations."
> 【中文】归纳结论至少要两条源结论支撑；每条模式按支撑观测的数量赋一个置信度。
> —— 同上

另外还有独立的 **contradiction 结论类型**（存储层明确列了 deductive / inductive / contradiction 三类）：

> "**Documents**: Individual conclusions and artifacts (deductive, inductive, and contradiction conclusions, summaries, peer cards)"
> 【中文】文档=单条结论与工件：演绎、归纳、矛盾三类结论，加上摘要与 peer card。
> —— [Directional Representations](https://honcho.dev/docs/v3/documentation/features/advanced/directional-representations)

以及 dream run 的审计记录：`replaced_by` 指认“被哪条近重复项替换”、`created/removed` 逐条列出——**可审计，但不可回滚**：

> "Deletion in Honcho is **permanent and cannot be undone**. There is no soft delete, no trash, and no restore."
> 【中文】Honcho 的删除是永久的：没有软删、没有回收站、没有恢复。
> —— [Deleting Data](https://honcho.dev/docs/v3/documentation/features/advanced/deleting-data)

### 5.3 用户说「我不是这个意思」时的实际路径

| 场景 | 内置 | Honcho |
|---|---|---|
| 纠正一句 | 模型下一轮 `patch`/`remove` 对应条目 | 新消息进 deriver，通常会生成新结论；旧的要等 dreamer 判定“知识更新”才删 |
| 我要求它别记 | 模型删条目；或 `write_approval` 拒绝 staged 写入 | 删 conclusion（永久）；`set_card` 整体替换（也会整体覆盖，不合并） |
| 我要看它记了什么 | `cat ~/.hermes/memories/*.md`、`/journey` | `honcho_profile` / `honcho_context` / dashboard |
| 我要撤销一次错误学习 | 无版本回滚，只能手改 | 无回滚；有 dream run 审计，但只能重写/删除 |

`set_card` 的覆盖语义值得单独记：**它替换整张卡，不是合并**，最多 40 条。【文档：[Peer Card](https://honcho.dev/docs/v3/documentation/features/advanced/peer-card)】

### 5.4 唯一有“衰减”的是技能，不是记忆

内置记忆没有过期机制，但 agent 自创的技能有：

> "Skills unused for `stale_after_days` (14) become stale; skills unused for `archive_after_days` (30) are moved to `~/.hermes/skills/.archive/`."
> 【中文】14 天没用转 stale，30 天没用归档到 `.archive/`（可恢复，从不自动删除）。
> —— [Curator](https://hermes-agent.nousresearch.com/docs/user-guide/features/curator)

也就是说：**“事实”不过期，“方法”会过期**。这个划分对做学习助手很有参考价值。

---

## 6. Honcho 的机制拆解

### 6.1 四个原语

| 原语 | 含义 |
|---|---|
| **Workspace** | 硬隔离边界（一个应用/租户一个） |
| **Peer** | 任何持久实体（用户、agent、NPC）；可以被观察、被建模 |
| **Session** | 有时间边界的交互线程；摘要与最近消息的局部单位 |
| **Message** | 触发推理的最小单位；可以是对话、文档、用户动作 |

推论：**跨会话累积发生在 Peer 上，不发生在 Session 上**。这正是“换会话后它还认识你”的实现基础。

### 6.2 representation 怎么长出来

1. 写消息 → 立即落库 + 入队（按 session 保序）；
2. deriver 抽 explicit premise 与 deductive conclusion；
3. 每 20/60 条消息出短/长摘要；
4. dreamer 周期性做 deduction（知识更新、逻辑蕴含、矛盾、peer card）+ induction（模式、偏好、特质、相关性，带 confidence）；
5. 产物写进向量集合，供 `representation()` / `context()` / `chat()` 检索。

### 6.3 dialectic 到底是什么

学界/哲学意义上的“辩证”容易让人以为是两个 agent 互相辩论。**实际实现是：对 representation 做一次带工具的检索+合成问答**。

> "When you call `peer.chat(query)`: 1. Honcho searches through the peer's peer card and representation … 2. Retrieves conclusions semantically relevant to your query 3. Combines them with segments of source messages … 4. Synthesizes them into a coherent natural language response"
> 【中文】`peer.chat(query)` 依次做：查 peer card 与 representation → 语义检索相关结论 → 必要时拼接源消息 → 合成一段自然语言回答。
> —— [Chat Endpoint · How Honcho Answers](https://honcho.dev/docs/v3/documentation/features/chat)

“辩证”的成分体现在 Hermes 插件的多趟深度上（Pass 0 提问 / Pass 1 自审找缺口 / Pass 2 检查与前几趟的矛盾并做最终综合），而不是两个模型对辩：

> "Pass 1: Self-audit — identifies gaps in the initial assessment and synthesizes evidence from recent sessions. Pass 2: Reconciliation — checks for contradictions between prior passes and produces a final synthesis."
> 【中文】第 1 趟自审找缺口补证据；第 2 趟调和，检查前几趟之间的矛盾后给最终综合。
> —— [Honcho Memory · Dialectic Depth](https://hermes-agent.nousresearch.com/docs/user-guide/features/honcho)

### 6.4 directional vs unified 到底在说什么

底层是 **`(observer, observed)` 二维集合**：每个视角一份独立的 representation。

> "**Collection**: A unique (observer, observed, workspace) tuple containing documents"
> 【中文】集合 = (观察者, 被观察者, workspace) 三元组，里面装文档。
> —— [Directional Representations](https://honcho.dev/docs/v3/documentation/features/advanced/directional-representations)

四个开关，每个 peer 两个：

| 开关 | 含义 |
|---|---|
| `observeMe` | 用**自己发的消息**建模自己 |
| `observeOthers` | 观察**对方发的消息**，形成“我对他的看法” |

两种预设：

| 预设 | user | ai | 语义 |
|---|---|---|---|
| `directional`（默认） | me:on, others:on | me:on, others:on | 双向全开；AI 既建模用户，也建模自己；支持跨 peer 辩证 |
| `unified` | me:on, others:off | me:off, others:on | 单观察者池；AI 只建模用户，用户只建模自己 |

【文档：[Honcho Memory · Observation](https://hermes-agent.nousresearch.com/docs/user-guide/features/honcho#observation-directional-vs-unified)】

直白说：`directional` 关心“**这个 AI 眼中的你**”和“**你眼中的这个 AI**”是两份不同的东西；`unified` 只保留“AI 眼中的你”这一份，省一半推理。

### 6.5 查询时怎么用

三种粒度：

| 调用 | 返回 | 典型用途 |
|---|---|---|
| `session.context(tokens, peer_target, search_query)` | 摘要 + 最近消息（+ 指定 peer 的 representation 与 card） | 直接拼进 prompt |
| `peer.chat(query)` | 自然语言合成答案（可 `include_evidence` 拿证据链） | 让 agent 自己问“用户偏好什么语气” |
| `representation(peer, target=…)` | 结构化结论子集（可按语义过滤） | 面板/分析，不经 LLM |

Hermes 插件默认 `recallMode: hybrid`：既自动注入，也把 5 个工具暴露给模型，让模型自己决定要不要再查。

---

## 7. 可验证性：哪些站得住

| 断言 | 证据 | 结论 |
|---|---|---|
| 内置记忆是两个文件、2200/1375 字符、`§` 分隔 | 文档 + 源码 | **确证** |
| 会话内写入对当前会话不可见（冻结快照） | 文档 + 源码注释 | **确证** |
| 后台复盘默认每 10 个用户回合 / 10 次工具迭代 | 源码默认值 | **确证** |
| 复盘用的是 fork 出来的第二个 agent，复用 prompt cache | 文档 + 源码 | **确证** |
| 官方核心没有点赞/点踩采集 | 插件目录反证 | **确证（以“不存在于核心”为准）** |
| Honcho 默认不随 Hermes 安装 | 文档明确写“不再打包” | **确证** |
| Honcho 结论有 premise/conclusion/confidence 结构 | 文档 + 数据结构示例 | **确证** |
| dreamer 阈值 50 条 / 8h / 60min 空闲 | 文档 | **确证（文档级，未读实现）** |
| Honcho 注入在 user message、默认不设 token 上限 | 插件 README + 配置表 | **确证** |
| 技能 14/30 天衰减 | 文档 | **确证（文档级）** |
| “越用越懂你”的效果 | 只有厂商叙事 | **未证实（见 §8）** |

### 两处“文档与实现/文档自身”不一致，值得记下

1. **“每轮都分析”是文档的简化说法。** Hermes 的 Honcho 页写：

   > "Dialectic reasoning: After each conversation turn (gated by `dialecticCadence`), Honcho analyzes the exchange and derives insights…"
   > —— [Honcho Memory](https://hermes-agent.nousresearch.com/docs/user-guide/features/honcho)

   但按 Honcho 自身文档，**抽取洞察的是 deriver（每条消息）**，而 `dialecticCadence` 控制的是**插件多久去问一次 Honcho**（`peer.chat()`）。两者被这句话揉在了一起。工程上应理解为：写入每轮都有，**“问”是节流的**。

2. **`contextTokens` 默认值与“截断”表述的张力。** 配置表写默认 `null`（不设上限），但架构段又说“两层拼接后按 `contextTokens` 截断”——只有设了值才截断。默认情况下真正的闸是 Hermes 侧的 10 万字符安全上限。

---

## 8. 未证实 / 存疑

### 8.1 只有营销口径、没有机制支撑的说法

| 说法 | 出处 | 判断 |
|---|---|---|
| "Honcho has defined the Pareto Frontier of Agent Memory" | [Honcho 文档首页](https://honcho.dev/docs/v3/documentation/introduction/overview) + [evals 页](https://honcho.dev/evals/) | 厂商自评，评测方法未独立复核 → **存疑** |
| "earn your agents higher retention, more trust, and help you build data moats" | 同上 | 商业叙事，无数据 → **未证实** |
| "Reasoning handles contradictions gracefully" | [Peer Representations](https://honcho.dev/docs/v3/documentation/core-concepts/representation) | 机制存在（dreamer 的 contradiction/知识更新），但“优雅”是效果判断 → **机制确证，效果存疑** |
| "越用越懂你" | Nous 官方 slogan（"The self-improving AI agent"）+ 二手文章标题 | 是产品定位，不是可测量结论 → **未证实** |

### 8.2 二手文章里与一手来源冲突的点（不要照抄）

以两篇流传较广的中文文章为例，它们能帮着定位一手文档，但**具体数字和机制多处对不上**：

| 二手说法 | 一手事实 | 出处对比 |
|---|---|---|
| “调用了 5 次及以上工具”就生成技能 | 当前 `main` 分支默认是 **10 次工具迭代**（`creation_nudge_interval: 10`）；且“生成技能”是提示词让复盘模型判断，不是硬阈值触发 | [腾讯云文章](https://cloud.tencent.com.cn/developer/article/2699119) vs [agent_init.py#L1219](https://github.com/NousResearch/hermes-agent/blob/main/agent/agent_init.py#L1219) |
| “会话检索…再由 LLM 做摘要注入上下文” | 官方明确：**no LLM summarization, no truncation**，直接返回原始消息 | 同上 vs [Persistent Memory](https://hermes-agent.nousresearch.com/docs/user-guide/features/memory) |
| “压缩即整合…把有用内容压缩进 3575 字符限制里” | 上下文压缩与记忆文件是两套东西；压缩不会写进 MEMORY.md/USER.md | 同上 vs [Persistent Memory](https://hermes-agent.nousresearch.com/docs/user-guide/features/memory) |
| “Honcho 在 **12 个身份层**里同时建模” | 一手文档里只有 peer / session / observer-observed 这些维度，**找不到“12 层”** | 同上 vs [Directional Representations](https://honcho.dev/docs/v3/documentation/features/advanced/directional-representations) |
| “四层内存系统”（提示词记忆/会话检索/技能/Honcho） | 官方文档没有“四层”这个提法；且 Honcho 是可选项，与前三者不是同一层级 | [腾讯云文章](https://cloud.tencent.com.cn/developer/article/2699119) vs [Memory Providers](https://hermes-agent.nousresearch.com/docs/user-guide/features/memory-providers) |
| “Blank Slate 模式下记忆捕获默认关闭” | 官方 Blank Slate 主要讲技能播种；记忆默认 `memory_enabled: true`。该说法**未找到一手依据** | [华为云文章](https://bbs.huaweicloud.com/blogs/501217) vs [Persistent Memory · Configuration](https://hermes-agent.nousresearch.com/docs/user-guide/features/memory) |

### 8.3 我没找到一手来源的问题

- **隐式行为信号**（重试、复制、停留、编辑自己上一句）：在 Hermes 文档、记忆/复盘源码、Honcho 文档里都没有采集机制。只能说“截至本次检索未发现”，不能断言永远没有。
- **记忆条目的时间衰减 / 置信度**：内置没有；Honcho 文档里的 confidence 只出现在 **inductive** 结论上，且没有“按时间衰减”的规则（dreamer 只做合并与矛盾消解）。
- **Honcho 效果的独立评测**：只找到厂商自己的 evals 页与博客，没有第三方复现。
- **“Hermes 官方推荐 Honcho 作为默认记忆”**：不成立。相反，文档把 Honcho 放在插件目录，并明确“只有一个外部 provider 能启用”。

---

## 9. 可迁移到本项目的候选机制（只是候选，不是方案）

前提：本项目是单机 FastAPI + LangGraph + pgvector，**每轮重建上下文**（不像 Hermes 那样靠 prefix cache 省钱），现有偏好是 `users` 表上的 4 个类型化字段（`output_format` / `depth` / `example_quality_threshold` / `preferred_tools`），学习入口在 [backend/preferences/learner.py](../../backend/preferences/learner.py)，每轮对话前在 [backend/services/chat_service.py](../../backend/services/chat_service.py) 里 `await learner.learn(...)`。

下面每条只回答两件事：**机制是什么**、**搬到我们这儿要付什么代价**。

### A. 把“学习”挪到回合结束之后（Hermes 的后台复盘）

- **机制**：一轮对话结束后，另起一次 LLM 调用（或 fork）复读这段对话，判断“有没有值得记的”，再由它调用写入工具。
- **在我们这里的代价**：
  - 现在 `learner.learn` 是在 graph 之前 `await` 的，改成回合后意味着**偏好晚一轮生效**，要接受这个语义变化；
  - SSE 流结束后要能在后台跑（`asyncio.create_task` / BackgroundTasks），但单机进程重启会丢任务，需要一张“待复盘”表做补偿；
  - 每 N 轮一次额外 LLM 调用 = 真实 token 成本，且与现有 `_llm_extract` 的调用会重复，需要合并成一次。

### B. 写入由模型自己调工具 vs 外部抽取

- **机制对比**：Hermes 内置 = 模型调 `memory` 工具写（写入方是对话模型本身）；Honcho = 服务端 deriver 抽取（写入方是外部服务）。
- **在我们这里的代价**：
  - “模型自己调工具”要在 LangGraph 里加一个可写记忆的 tool 节点，并处理“模型没调”“调了但写错”的情况；好处是不用新服务；
  - “外部抽取”要一个独立抽取器（可以就是一个 JSON prompt），与主对话解耦、可重跑；代价是要新增表、去重逻辑与失败重试；
  - 无论哪条，都要决定**写入是否经过用户可见的审批**（Hermes 的 `write_approval`），否则“AI 偷偷记错我”会变成信任问题。

### C. 把“用户画像”和“环境/项目事实”分开存

- **机制**：Hermes 用 `USER.md` 与 `MEMORY.md` 两个 target，并在提示词里强制“一条事实只进一个库”。
- **在我们这里的代价**：
  - 现在是单表 4 字段，拆成“用户偏好 / 教学素材事实”两类要迁移 + 改读取路径（`PreferenceManager.get`、Redis 缓存 key、`load_user_context`）；
  - 对学习助手更自然的切法可能是“**稳定的你**（偏好）/ **这门课的你**（知识点掌握、易错点）”，但这会把 notebook 维度拉进来，改动比 Hermes 的双文件大。

### D. 自由文本 + 硬预算 + 超限报错

- **机制**：记忆不是 KV，而是一组自由文本条目；容量用字符硬上限卡住，超限让模型自己合并，不做自动压缩。
- **在我们这里的代价**：
  - 与现有 4 个类型化字段冲突：`depth: brief|detailed|deep` 是枚举，自由文本没法直接喂给 `select_tools` / `compose`；
  - 要么保留字段、把自由文本当“附加说明”注入 prompt（低成本，但两套真相容易打架），要么改成“自由文本 → 一次解析 → 字段”（多一次 LLM 调用，且要处理解析失败）；
  - “超限报错”要求写入方能看见容量状态，意味着写入接口要返回 usage，而不是静默成功。

### E. 两层注入 + 节奏节流

- **机制**：基础层（摘要 + 画像 + 卡片）低频刷新；补充层（一次合成问答）更低频；两层都截断到预算。
- **在我们这里的代价**：
  - 我们没有 prefix cache 依赖，注入位置（system vs user）不敏感，**这一条的一半收益用不上**；
  - 但“节流”仍然值得：现在偏好每轮都查（Redis 挡了一层），如果加“每轮都让 LLM 合成一段用户画像”，成本会立刻上去；
  - 需要按会话存 turn 计数（Redis 已有会话状态，可复用），并接受“画像晚一轮”。

### F. 周期性合并（dreamer 式）

- **机制**：不是每次写入都合并，而是攒够 N 条新结论 + 冷却时间 + 空闲窗口，再批量做去重、矛盾消解、归纳。
- **在我们这里的代价**：
  - 单机没有常驻调度器，要么加 APScheduler/后台协程，要么挂在“用户下次登录/下次对话”这种惰性触发上；
  - 需要幂等锁（同一用户同一时刻只跑一个合并），否则并发对话会重复合并；
  - pgvector 天然适合存结论向量，但“结论”这张表本身要新建，且要能从 `conversations/messages` 回溯证据。

### G. Peer card：常驻的小卡片 + 其余按需检索

- **机制**：把最重要的 20–40 条事实做成一张“永远在上下文里”的小卡，其余结论走检索。
- **在我们这里的代价**：
  - 这是我们现有 4 字段最自然的升级形态：字段保留为“行为参数”，再加一张 `preference_card`（JSONB 或独立表）；
  - 每次对话固定多几百 token，换来“不用检索也知道你是谁”；
  - 要定“什么能上卡”（Hermes 用 `INSTRUCTION:` / `PREFERENCE:` / `TRAIT:` 前缀约束），否则卡片会被一次性信息污染。

### H. 显式反馈通道（观察：官方核心没有，社区插件才有）

- **机制**：👍/👎 或“这条不对”按钮，把信号转成下一轮 prompt 里的一条注记，或直接触发一次记忆修正。
- **在我们这里的代价**：
  - 这是**最便宜的显式信号**，也最符合“用户不要可调面板、但可以点一下”的诉求；
  - 前端要加一个轻量入口（不一定是面板：消息旁一个小按钮即可）；
  - 后端要一张 feedback 事件表 + “如何消费”的规则（只记事件不消费 = 白做）；
  - 风险：点踩的语义模糊（是内容错、格式错、还是太慢），需要一次追问或几个预设理由，否则学到的可能是噪声。

### 不建议直接照搬的两点

- **`contextTokens` 默认不设上限**：在本项目里等于把上下文预算交给外部服务，和“每轮重建上下文”的现状叠加会放大成本。
- **会话内冻结快照**：Hermes 这么做是为了 prefix cache；学习助手用户会预期“刚说完就生效”，照搬会显得迟钝。

---

## 附：一手来源清单

**Hermes Agent 官方文档**
- [Persistent Memory](https://hermes-agent.nousresearch.com/docs/user-guide/features/memory)
- [Memory Providers](https://hermes-agent.nousresearch.com/docs/user-guide/features/memory-providers)
- [Honcho Memory](https://hermes-agent.nousresearch.com/docs/user-guide/features/honcho)
- [Skills System](https://hermes-agent.nousresearch.com/docs/user-guide/features/skills)
- [Curator](https://hermes-agent.nousresearch.com/docs/user-guide/features/curator)
- [Memory Provider Plugins（hook 契约）](https://hermes-agent.nousresearch.com/docs/developer-guide/memory-provider-plugin)

**Hermes Agent 源码（`main`）**
- [`agent/background_review.py`](https://github.com/NousResearch/hermes-agent/blob/main/agent/background_review.py)（复盘提示词）
- [`agent/review_signals.py`](https://github.com/NousResearch/hermes-agent/blob/main/agent/review_signals.py)（两个计数器）
- [`agent/agent_init.py`](https://github.com/NousResearch/hermes-agent/blob/main/agent/agent_init.py)（默认 10 轮 / 10 次）
- [`tools/memory_tool.py`](https://github.com/NousResearch/hermes-agent/blob/main/tools/memory_tool.py)（工具描述与容量语义）
- [`tools/memory_tool_store.py`](https://github.com/NousResearch/hermes-agent/blob/main/tools/memory_tool_store.py)（`§` 分隔、冻结快照）
- [`plugin-catalog/reaction-feedback.yaml`](https://github.com/NousResearch/hermes-agent/blob/main/plugin-catalog/reaction-feedback.yaml)、[`thumbs-fix.yaml`](https://github.com/NousResearch/hermes-agent/blob/main/plugin-catalog/thumbs-fix.yaml)（显式反馈只存在于社区插件）

**Honcho 官方文档**
- [Overview](https://honcho.dev/docs/v3/documentation/introduction/overview)
- [Architecture](https://honcho.dev/docs/v3/documentation/core-concepts/architecture)
- [Reasoning](https://honcho.dev/docs/v3/documentation/core-concepts/reasoning)
- [Peer Representations](https://honcho.dev/docs/v3/documentation/core-concepts/representation)
- [Chat Endpoint](https://honcho.dev/docs/v3/documentation/features/chat)
- [Get Context](https://honcho.dev/docs/v3/documentation/features/get-context)
- [Dreaming](https://honcho.dev/docs/v3/documentation/features/advanced/dreaming)
- [Peer Card](https://honcho.dev/docs/v3/documentation/features/advanced/peer-card)
- [Directional Representations](https://honcho.dev/docs/v3/documentation/features/advanced/directional-representations)
- [Reasoning Configuration](https://honcho.dev/docs/v3/documentation/features/advanced/reasoning-configuration)
- [Deleting Data](https://honcho.dev/docs/v3/documentation/features/advanced/deleting-data)
- [Hermes Agent + Honcho 集成指南](https://honcho.dev/docs/v3/guides/integrations/hermes)

**Honcho 插件源码**
- [`hermes-plugin-honcho`](https://github.com/plastic-labs/honcho/tree/main/hermes-plugin-honcho)（README 与 `__init__.py`）

**二手（仅用于定位，未作为结论依据）**
- [华为云社区：Hermes 记忆系统：Hermes 为什么会越用越懂你](https://bbs.huaweicloud.com/blogs/501217)
- [腾讯云社区：Hermes Agent：揭秘四层内存系统与学习循环](https://cloud.tencent.com.cn/developer/article/2699119)
- [36氪：爆火 Hermes 的 10 个问题，90% 的人都搞错了](https://36kr.com/p/3766213572657670)
