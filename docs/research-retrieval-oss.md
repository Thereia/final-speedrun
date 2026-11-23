# 开源学习/资料问答产品：检索触发与查询词来源

调研对象：Open Notebook、SurfSense、AnythingLLM、Kotaemon、RAGFlow。
方法：只读上游仓库源码与仓库内自带文档（不运行被测项目、不改本仓库），所有结论附路径+行号。
读取的版本（克隆于 2026-11-23，均为该时点默认分支 HEAD）：

| 产品 | 仓库 | HEAD | 备注 |
|---|---|---|---|
| Open Notebook | lfnovo/open-notebook | `0c1e7ab` | Python / LangGraph |
| SurfSense | MODSetter/SurfSense | `b764f28`（2026-11-03） | 已重构为本地版 `surfsense_local/` |
| AnythingLLM | Mintplex-Labs/anything-llm | `472b1e3`（2026-11-21） | Node |
| Kotaemon | Cinnamon/kotaemon | `9ad3e4e`（2026-05-30） | `libs/ktem` + `libs/kotaemon` |
| RAGFlow | infiniflow/ragflow | 默认分支 HEAD | 已重写为 Go，Python 版 `graphrag/` 不复存在 |

RAGFlow 一节按当前 Go 代码写；网上流传的 `graphrag/search.py`、`rag/nlp/query.py` 在本 HEAD 已删除，本次未能读到（见文末）。

## 0. 一句话结论

同一类产品里三种形态都存在，且**形态的选择通常不是「检索更准」而是「谁承担循环成本」**：Open Notebook 把「搜几次」交给一次性的策略模型（B），SurfSense 把 Basic/Agentic 做成两个并存的线程模式（A / C），AnythingLLM 的 query/chat 同一段检索代码、差别只在「零命中时是否还让模型说话」（A），Kotaemon 在一个产品里同时提供 Simple/Complex/ReAct/ReWOO 四种可切换形态（A/B/C），RAGFlow 则按 reasoning level 在固定管线（A）与 ReAct agent（C）之间分流。

## 1. Open Notebook（B：规划式多查询预检索）

- **触发点**：代码固定的三段图，没有任何工具调用。`graphs/ask.py:194-201`：`agent → trigger_queries → provide_answer → write_final_answer → END`。
- **查询词怎么来**：先让模型输出 `Strategy{reasoning, searches[]}`，每个 `Search{term, instructions}`，`term` 是检索词，`instructions` 是「要从这次检索里抽取什么」（`ask.py:40-52`）。提示词举例一条问题拆成 3 条（`prompts/ask/entry.jinja:25-29`），并在 schema 描述里写「You can add up to five searches」（`ask.py:49-52`）。
- **最多几条 / 是否并行**：上限 **5 只是提示词里的约定**。代码只过滤 `term` 为空的项，过滤后为空就抛错（`ask.py:95-102`），**没有截断到 5 的逻辑**。扇出用 LangGraph `Send` 逐条发到同一节点（`ask.py:112-125`），同一 superstep 内并发执行（LangGraph Send 语义）。
- **每条检索的规模**：`vector_search(term, 10, True, True)`——每条查询取 10 条，来源+笔记都搜，相似度下限 0.2，结果按 similarity 降序重排（`ask.py:134-140`，`domain/notebook.py:952-989`）。
- **结果怎么进入生成**：**两段式**。每条查询各自把原始 chunks 塞进 `prompts/ask/query_process.jinja:25-27`，让模型写一段「针对这条子查询的部分答案」；终稿只拿到这些**部分答案文本**，不拿原始 chunks（`prompts/ask/final_answer.jinja:19-23` 的 `{{answers}}`）。所以「检索结果 → 上下文」的原始通道只在第二阶段，第一阶段就把它们压成了散文。
- **引用与编号**：要求模型直接写文档 ID，形如 `[source:xxx]` / `[note:xxx]` / `[insight:xxx]`（`query_process.jinja:31-51`，`final_answer.jinja:33-41`），没有 `[1]` 编号体系。**没有后端后校验**：`ids` 只是拼进提示词（`ask.py:144-145`），前端把 `[source:…]` 解析成可点链接（`frontend/src/lib/utils/source-references.tsx:41-49`），编造的 ID 不会被后端剔除。
- **上限/失败/零命中**：无轮数概念（一次规划 + 一轮检索）。零命中时该分支返回空列表（`ask.py:141-142`），终稿照常生成（只有部分答案里没有它），没有「检索不到就拒答」的分支；模型返回空 `searches` 时报 `ExternalServiceError` 并提示换策略模型（`ask.py:96-102`）。
- **流式**：策略、每条部分答案、终稿分别以 SSE 事件推给前端（`api/routers/search.py:85-113`）。

## 2. SurfSense（A + C 并存：Basic 线程 / Agentic 线程）

当前 HEAD 的产品语义：新建会话在输入框选 **Basic (Q&A)** 或 **Agentic**（`docs/proposals/file-agent/06-product-shape.md:37`），两条路径的取证据方式完全不同。

**Basic（A）**
- 触发点：代码固定，一次检索、一次生成。`modules/chat/router.py` 的 `_ground()` 里直接 `retrieve(session, workspace_id, payload.text, ...)`（`modules/chat/router.py:727-733`）。
- 查询词：**用户原句**，无改写、无多查询（全仓 `retrieve(` 只有 chat 与 agent 工具两处调用点）。
- 检索：混合检索，FTS5/BM25 关键词腿与 sqlite-vec 向量腿各取 `CANDIDATES=20` 候选，加权融合后取 `top_k=5`（`shared/search.py:20-90`）。
- 进入生成：命中 chunk 变成 `[n]` 编号的 `<document>` `<retrieved_context>` 片段，按文档分组（`modules/chat/prompt.py:108-145`）。
- 引用：模型写 `[n]`，服务端 `resolve_citations()` 把 `[n]` 改写成 `[citation:<chunk_id>]`，**不在本轮 citations 里的编号直接删掉**（`prompt.py:148-185`）。
- 零命中：换成一段专门的 `_NO_SOURCES` 指令，要求先说明知识库没覆盖、再决定是否用常识，禁止编 ID（`prompt.py:18-22`）。语料还在索引时另有 `_STILL_READING` 文案（`prompt.py:24-35`）。
- 重要设计：Basic 线程的模型**从不调工具**（`docs/proposals/plugins/README.md:27`，对应 ADR 0052），插件由应用先用两次结构化小模型调用决定、再由应用自己去调。

**Agentic（C）**
- 触发点：模型在 opencode 的循环里自己决定是否搜、搜几次；检索是一个 MCP 工具 `search_sources`（注册名 `surfsense_search_sources`，`modules/agent/tool_endpoint/search_sources.py:32-50`、`registration.py:24`）。
- 工具输入：单个 `query` 字符串（描述写「用户的说法或接近的说法」）；输出：最多 5 条命中，每条带 citation label、`sources/` 下的文件路径和行号（`search_sources.py:32-50`，`retrieve(...)` 用默认 `top_k=5`，`:68`）。
- 零命中/未就绪：返回提示文本而不是报错，引导改用 `grep` 在 `sources/` 里找（`search_sources.py:21-30`、`:66`）。
- 结果进入生成：作为工具结果原样回到对话，模型自己决定信多少。
- 检索不是唯一取证据路径：提示词同时让模型用 `read` / `grep` 直接读 `sources/` 里的文件（`modules/agent/agent_threads/scope_note.py:33`）。
- 引用：会话结束时从**状态为 completed 的 `search_sources` 工具输出**里抽出 label 集合，只有这些 chunk 能成为引用（`modules/agent/agent_threads/citations.py:21-37`），再用与 Basic 相同的 `resolve_citations()` 收口，其他方括号数字一律丢弃（`docs/architecture/agent.md:272`）。
- 次数上限：SurfSense 侧**没有找到步数/工具调用次数上限**；循环由 opencode 承担，文档明确写「There is no limit on waiting」（`docs/architecture/agent.md:154`），并靠上下文压缩（`compaction`）维持（`docs/architecture/agent.md:67`）。

## 3. AnythingLLM（A：单查询预检索）

- **三种模式**：`automatic` / `chat` / `query`（`server/utils/chats/stream.js:22`，`:28`）。
- **触发点**：`query` 与 `chat` 走**同一段**检索代码——`VectorDb.performSimilaritySearch({ input: updatedMessage, similarityThreshold, topN, rerank })`（`stream.js:186-195`）。而 `automatic`（能调工具时）在检索**之前**就把请求交给 `@agent` 提前返回（`stream.js:44-53`），即「工具式」分支不经过这段预检索。
- **查询词怎么来**：`updatedMessage` 只经过斜杠命令展开（`grepCommand`，`stream.js:35`），**没有改写、没有多查询**。`server/` 下 grep `rephrase` 无命中（负面证据）。
- **检索参数**：`topN` 默认 4、`similarityThreshold` 默认 0.25、`openAiHistory` 默认 20（`server/models/workspace.js:75-96`）；可切开 `rerank`（`stream.js:203`）。
- **query vs chat 的真实差异**：
  1. 工作区**没有任何向量**时，`query` 直接返回固定拒答文案、不调模型；`chat` 继续（`stream.js:111-137`）。
  2. `query` 模式下检索+回填+固定文档全空时，同样直接拒答、不调模型（`stream.js:243-268`）；`chat` 允许用通用知识答。
  3. 官方 API 文档写明 Query「does not recall chat history」（`server/endpoints/api/workspace/index.js:611`）。
  4. 两者检索用的都是用户原句。
- **结果进入生成**：命中 chunk 与「固定文档」「解析文件」一起进 `compressMessages({ systemPrompt, userPrompt, contextTexts, chatHistory })`（`stream.js:298-306`），无编号；默认系统提示词只要求「根据以下对话、相关上下文和追问回答」（`server/models/systemSettings.js:39-40`）。
- **引用**：不是模型生成的编号，而是把本次命中作为 `sources` 随回复返回给 UI，`text` 截到 1,000 字符加「...continued on in source document...」（`stream.js:171-174`）；`fillSourceWindow` 还会用历史补齐上下文（`stream.js:224-232`）。**没有引用后校验**——UI 展示来源与模型是否真的引用无关。

## 4. Kotaemon（同一产品里 A/B/C 都可选）

- **四种可切换模式**：`simple`（Simple QA）、`complex`（Complex QA）、外加 ReAct、ReWOO（`libs/ktem/ktem/reasoning/simple.py:475-486`、`:599-609`，`react.py`、`rewoo.py`）。
- **Simple（A）**：`retrieve(message, history)` 直接拿用户原句（`simple.py:108-148`）。文件中**保留了**用 LLM「结合历史生成检索 query / 返回 0 表示不必检索」的 `AddQueryContextPipeline`（`simple.py:42-84`），但 `retrieve()` 里那段调用被整块注释掉、`query = message`（`simple.py:111-125`）——改写能力存在，默认路径不用。
- **多路召回**：`retrievers: list[...]` 用**同一个 query** 依次问每个索引，按 `doc_id` 去重（`simple.py:129-148`）；单索引默认 `top_k=5`、`retrieval_mode="hybrid"`（`libs/ktem/ktem/index/file/pipelines.py:102-103`）。
- **Complex（B）**：先把问题拆成**最多 3** 个子问题（提示词原文 "at most 3"，`libs/ktem/ktem/reasoning/prompt_optimization/decompose_question.py:33-40`），然后**串行**逐个「检索→生成子答案」，最后用「主问题证据 + 所有子问答文本」生成终稿（`simple.py:488-519`、`simple.py:521-559`）。注意是串行循环，不是并行。
- **ReAct / ReWOO（C / B 变体）**：ReAct 是工具循环，ReWOO 是「先规划再执行」的 planner/worker 结构（`reasoning/react.py`、`reasoning/rewoo.py`）。
- **进入生成**：`PrepareEvidencePipeline` 把 docs 拼成 evidence 文本块，与问题一起给 `AnswerWithContextPipeline`（`simple.py:552-556`）。
- **引用**：要求模型用 `【n】` 内联引用（`libs/kotaemon/kotaemon/indices/qa/citation_qa_inline.py:72` 的 `CITATION_PATTERN`）。展示前 `prepare_citations()` 会把引用文本与检索文档做**文本片段匹配**（`match_evidence_with_context`），匹配上的才高亮、才计入 with_citation（`citation_qa.py:322-366`）；带 LLM 相关性分时，低于 `CONTEXT_RELEVANT_WARNING_SCORE`(默认 0.3) 会给出「上下文不足」警告（`citation_qa.py:36-37`、`:382-392`）。
- **零命中**：证据里既无可高亮引用也无其他引用时，直接显示 `<b>No evidence found.</b>`（Simple 见 `simple.py:232`，Complex 见 `:570`）。

## 5. RAGFlow（A 为主，agentic reasoning level 走 C）

- **chat 管线（A）**：推理等级非 `agentic` 时走固定管线「vector/hybrid search → rerank → 生成」（`internal/service/chat_pipeline.go:204-205`）。
- **查询词整形**（都在检索前，逐项可关）：`refine_multiturn` 用 LLM 把多轮问题重写为**一个**独立问题并替换原句；`cross_languages` 用 LLM 翻译成目标语言并**替换**原句；`keyword` 用 LLM 抽 3 个关键词后**追加**到原句尾部（`chat_pipeline.go:671-719`，`internal/service/generator.go:44-51`，关键词提示词 `internal/rag/prompts/keyword_prompt.md`）。三条都是「把一句查询改得更好」，不产生多条并行子查询。
- **触发点（C）**：`reasoning level = agentic` 时交给 smart-reasoning agent，它自己跑检索、不回标准管线（`chat_pipeline.go:726-733` 注释）。agent 是 ReAct 循环，工具集由 YAML 模板声明（`internal/agentic_rag/config.go:44-56`），循环上限 `defaultMaxIterations = 120`，可被请求或环境变量覆盖（`internal/agentic_rag/agent.go:125-140`）。
- **引用**：普通管线是「提示词要求模型输出 `[ID:N]`」+ 一道**用 embedding 相似度反推每句话来自哪个 chunk** 的 `InsertCitations` 猜测；agentic 管线反过来——模型每行事实已带 `chunk_id: <id>`，服务端确定性抽取编号（`internal/agentic_rag/citations.go:26-36` 的注释把这两种范式写成了对比）。
- **上限/失败**：`refine_multiturn`、`cross_languages`、`keyword` 任一步失败都只记 warning、回退到原句（`chat_pipeline.go:674-679`、`:697-701`、`:713-717`）。

## 6. 三种形态对照表

| | A 单查询预检索 | B 规划式多查询预检索 | C 工具式检索 |
|---|---|---|---|
| 产品 | AnythingLLM（query/chat）、SurfSense Basic、Kotaemon Simple、RAGFlow 标准 chat | Open Notebook（Strategy.searches）、Kotaemon Complex（拆 ≤3 子问题后串行） | SurfSense Agentic、Kotaemon ReAct/ReWOO、RAGFlow agentic、AnythingLLM `automatic`/`@agent` 分支 |
| 谁决定检索 | 代码 | 代码固定「先规划再搜」，规划内容由模型定 | 模型（每步自己决定搜不搜、搜什么） |
| 查询条数 | 1（RAGFlow 会追加关键词，仍是 1 条） | 2–5（Open Notebook 提示词约定 ≤5，代码不截断）；≤3（Kotaemon） | 无固定条数，受循环上限/上下文预算约束 |
| 并行 | 不涉及 | Open Notebook 并行（Send 扇出）；Kotaemon 串行 | 取决于模型：可连续多次串行工具调用 |
| 延迟代价（推断） | 最低：1 次 embedding + 1 次生成 | 中：1 次规划 + N 次并行检索 + N 次中间生成 + 1 次终稿；即使检索并行，中间生成仍是 N 次串行模型调用 | 最高且不可预测：模型每步都要一次完整推理，检索次数由模型决定，最坏情况受 120 步级上限约束 |
| 可控性代价（推断） | 最高：行为完全可预测、可缓存，但召回单一、问题模糊时无从补救 | 中：条数/并行度可调，但「规划错了整轮都错」，且中间答案会丢原始片段细节（Open Notebook 终稿只见散文） | 最低：不可预测、难评测、成本不可预估；换来的是多跳、追问式检索能力 |
| 引用可信度 | 中：AnythingLLM 无校验；SurfSense/Kotaemon 有编号或片段级后校验 | 中：ID 由模型写，无后端校验（Open Notebook） | 高（SurfSense/RAGFlow）：只允许「本轮工具真的返回过」的 chunk 成为引用 |

表中「延迟/可控性」两行为**结构推断**，不是实测；其余行均有上文行号证据。

## 7. 未证实 / 没找到

- **RAGFlow 的 Python 实现**：本 HEAD 已整体改为 Go，`graphrag/`、`rag/nlp/query.py` 不存在；社区文章里「多路召回」的 Python 代码本次未读到，故第 5 节只描述当前 Go 代码。RAGFlow 的「多路召回」在 Go 版里体现为向量/全文/rerank 的多腿融合，而非多条查询，此点只从管线注释（`chat_pipeline.go:204-205`）读到，未逐行核对召回实现。
- **SurfSense 的 MCP 调用上限**：`docs/architecture/agent.md:181` 写「a connect limit of 20 seconds and a call limit of 200」，字面像超时而非次数；未在代码里找到把「call limit」当次数用的地方，故不写成「最多 200 次检索」。
- **AnythingLLM 的 agent 检索工具**：`server/utils/agents/aibitat/plugins/` 列表里没有 RAG 检索插件（有 web-browsing / web-scraping / filesystem 等），`automatic` 模式是否通过别的注入方式拿工作区上下文，本次未追完。
- **Kotaemon 的 ReAct/ReWOO 具体触发细节**：只确认文件与类存在、属工具/规划式，未逐行读其工具清单与步数上限（`react.py:1-363`、`rewoo.py:1-518` 未读全）。
- **商业产品**（NotebookLM、ChatGPT 项目知识库等）：内部实现不可见，本文件未涉及；任何「它也是 B 形态」的说法都属外部推测。
- 所有被测项目均未运行，所有行为结论来自静态阅读；「并行/串行」「句内延迟量级」等运行时特性按框架语义或代码结构推断，已在表中标注。
