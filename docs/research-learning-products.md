# 学习类 / NotebookLM 式产品的问答与学习工作流调研

> 目的：为重做 agent 链路取参照，弄清「源材料问答 + 学习工作流」这类产品的检索模式、引用接地、状态机与任务模型。
> 方法：浅克隆仓库读源码（只读、不改、不提交）+ 厂商官方帮助页；二手文章只用于定位，不作结论依据。
> 证据标签：**【源码】**= 仓库源码（行号按下表提交）；**【文档】**= 仓库内自述架构文档；**【官方】**= 厂商帮助页/官方说明；**【推断】**= 我根据读到的东西推出的结论；**【未证实】**= 找不到一手来源。
> 抓取时间：2026-11-22（本机）。

## 0. 调研对象清单

| # | 对象 | 版本 / 提交 | 来源 | 读法 |
|---|---|---|---|---|
| 1 | Open Notebook（`lfnovo/open-notebook`） | `0c1e7abbd77411057d8feef02fc4588ec9a556d6`（2026-11-18） | https://github.com/lfnovo/open-notebook | 源码 + `docs/7-DEVELOPMENT/` |
| 2 | SurfSense（`MODSetter/SurfSense`） | `b764f2838969974fd1b0e8c386326039a0f3ad3a`（2026-11-03） | https://github.com/MODSetter/SurfSense | `surfsense_local/backend` 源码 + `docs/architecture/` |
| 3 | AnythingLLM（`Mintplex-Labs/anything-llm`） | `472b1e3f4715c6ccd38a099aecd4651a449188aa`（2026-11-21） | https://github.com/Mintplex-Labs/anything-llm | `server/` 源码 |
| 4 | NotebookLM 官方帮助 | 页面抓取 2026-11-22 | https://support.google.com/notebooklm/answer/16179559 · https://support.google.com/notebooklm/answer/16958963 · https://support.google.com/notebooklm/answer/16164461 | 官方帮助页正文 |

补注：三个仓库都是**默认分支浅克隆**，只代表该提交时刻的状态；SurfSense 这份快照已从「自研 LangGraph 后端」改成「桌面应用 + opencode 侧车」，与网上较早介绍不一致，本文只按提交说话。本轮的 3 个开源对象里选了 SurfSense 而不是 RAGFlow，选了 AnythingLLM 而不是 Dify（两者都能回答「节点怎么编排」这一问题，且体量可读完）。

---

## 1. Open Notebook（开源 NotebookLM 替代）

### 1.1 检索模式：不做请求分类，三种入口由用户自己选

- 三个入口并存，**没有分类器判断「点查 vs 总结」**：`POST /api/search`（用户显式选 `type: "text" | "vector"`，二选一，不混合）、`/api/search/ask`（多查询检索 + 综合）、notebook chat（不检索）。【源码】`api/routers/search.py:25-60`
- `Ask` 是全仓唯一「先规划再检索」的链路：一次结构化输出生成 `Strategy{reasoning, searches[]}`，提示词写明「最多 5 条检索」；每条检索自带 `instructions`，告诉下游「从这条检索里要抽什么」。【源码】`open_notebook/graphs/ask.py:40-52`、`prompts/ask/entry.jinja`
- 检索是**每条查询各自一次向量检索，取前 10 条**，并行 fan-out，再各自出一段「局部答案」，最后合成终稿——这是按「查询」扇出，不是按「文档/分段」扇出。【源码】`ask.py:112-125`（`Send` 扇出）、`ask.py:134-140`（`vector_search(term, 10, ...)`）
- **没有 map-reduce / 分层摘要**：长文档不进链路的「分段总结」环节，只靠两条腿——chunk 级向量检索（`fn::vector_search`）+ 上下文预算内截断（见 1.6）。【源码】`open_notebook/domain/notebook.py:952-1010`（chunk 级向量检索）、`open_notebook/utils/context_builder.py:102-259`（截断）
- 空检索不会触发别的策略：单条检索无结果 → 该分支直接返回空答案，被静默丢弃；模型输出空策略 → 抛 `ExternalServiceError` 而不是退化成纯聊天。【源码】`ask.py:141-142`、`ask.py:91-102`
- 范围限定：`notebook_ids` 作为可选过滤参数下沉到 SurrealQL 函数，文本检索、向量检索、Ask 扇出的每条查询共用同一套范围规则。【文档】`docs/7-DEVELOPMENT/decisions/ADR-008-notebook-scoped-search.md`

### 1.2 引用/接地：只靠提示词产出 `[document_id]`，前端负责渲染，没有服务端校验

- 引用由**模型按提示词自己写标记**：`... in between brackets like this: [document_id]`；提示词反复强调「不许编造 id、不许改前缀」，同一段话在 `query_process` 与 `final_answer` 各写了一遍。【源码】`prompts/ask/query_process.jinja:29-45`、`prompts/ask/final_answer.jinja:33-41`
- 服务端**不做引用校验**：`provide_answer` 把检索结果和 id 列表塞进提示词，模型输出原样进入下一步；终稿节点再把各局部答案拼进去。没有「把模型引用的 id 与检索集合求交」这一步。【源码】`ask.py:143-161`、`ask.py:169-191`
- 前端只做**解析 + 变成可点按钮**：正则 `(source_insight|insight|note|source):id`，容忍 `[a, b]`、重复前缀、双层括号等模型畸形输出。【源码】`frontend/src/lib/utils/source-references.tsx:46-76`、`:83-120`
- 结论：这是「**提示词约束 + 前端容错渲染**」路线，引用可信度靠模型自觉；仓内也没有把「引用了不存在的 id」当失败处理的逻辑。【源码】同上；【推断】渲染层对不存在 id 的行为取决于点击回调，未追到该处（见 §7）。

### 1.3 工作流/状态机：LangGraph，3 节点（Ask）或 1 节点（Chat），失败即抛

- 编排框架是 LangGraph `StateGraph`。Ask 的形状是 `START → agent(出策略) → (Send 扇出) provide_answer → write_final_answer → END`。【源码】`ask.py:194-201`
- Chat 与 Source Chat 都是**单节点图 + SQLite checkpoint**（`SqliteSaver`，`./data/sqlite-db/checkpoints.sqlite`），checkpoint 保存整段消息历史，节点用同步函数 + 新事件循环绕开同步 checkpointer。【源码】`open_notebook/graphs/chat.py:95-105`、`source_chat.py:221-233`；【文档】`docs/7-DEVELOPMENT/architecture.md:87-90`
- 失败处理是**统一异常分类 + 直接抛**：每个节点 `classify_error()` 归类成带用户话术的异常；空回答抛 `IncompleteGenerationError`，避免把空 AI 消息写进 checkpoint 被回放。**没有重试、没有降级分支、没有补偿节点**。【源码】`open_notebook/utils/error_classifier.py`、`chat.py:78-84`
- 只有检索层有一处「降级」：文本检索遇到 SurrealDB `search::highlight` 的 position overflow，退到向量检索；两条腿都挂则报错而不是返回空列表。【源码】`open_notebook/domain/notebook.py:923-940`

### 1.4 学习功能：没有出题/闪卡/复习，只有「转换」与「播客」两类产物

- 全仓 grep `flashcard|quiz|spaced|deck` 在 `open_notebook/ api/ frontend/src` **零命中**。【源码】grep 结果
- 学习类能力由两条独立管线提供：`transformation`（用户自定义提示词 → 对某个 source 跑一次，产出 `insight` 并入库、可被检索引用）与 podcast（独立 `episode` 管线）。两者都**挂在 source 上，不在问答链路上**。【源码】`open_notebook/graphs/transformation.py:1-60`、【文档】`architecture.md:87`（graphs 表）
- 也就是说：它把「学习」做成**可被引用的产物**（note / insight / podcast），而不是「掌握度状态」。【源码】数据模型 `source_insight`、`note` 见 `architecture.md:53-70`

### 1.5 流式与任务：SSE 只到「阶段」粒度，不可续看

- Ask 用 `stream_mode="updates"` 把**每个节点产出的整体**当一帧推：`type: strategy | answer | final_answer | complete | error`；`answer` 是某条检索的**完整局部答案**，不是 token。【源码】`api/routers/search.py:90-137`
- Source Chat 的帧是 `user_message / ai_message / context_indicators / complete / error`，同样是整段回复一次性出。【源码】`api/routers/source_chat.py:376-416`
- **没有帧序号、没有 `Last-Event-ID`、没有断线重放**；notebook chat 干脆是普通 JSON POST（`/chat/execute`），不流式。【源码】`api/routers/chat.py:316`
- 长任务是 job 化但不是问答：source 处理、embedding、podcast 走 `surreal-commands` worker，客户端轮询 `GET /api/commands/jobs/{job_id}`；问答本身同步在 API 里跑。【文档】`architecture.md:100-110`

### 1.6 上下文管理：token 预算 + 二分找「最大可放入前缀」

- 统一走 `context_builder.py`：用 `tiktoken o200k_base` 计 token；超预算时**二分搜索最大能放下的字符/token 前缀**，并带 16 token 的验证窗口，专门对付 BPE 计数非单调；放不下就连「截断提示」一起省掉并把状态标成 `omitted_budget`。【源码】`open_notebook/utils/context_builder.py:102-259`
- 预算是「可分账」的：长文档超预算时，先给 insights 留 20% 预算（`SOURCE_INSIGHT_BUDGET_RATIO = 0.2`），剩余全给正文；`total_tokens` 按最终渲染结果复算。【源码】`context_builder.py:37`、`:424-488`
- 每个 source 在上下文里的颗粒度是**用户逐条勾选的三挡**字符串协议：`"not in context" / "insights" / "full content"`（前端共用，注释要求不要改）。【源码】`context_builder.py:12-14`、`:283-323`
- Source Chat 给单篇上下文 `max_tokens=50000`；多轮历史**不裁剪**——checkpoint 里全部消息原样拼进 `[SystemMessage] + messages`。【源码】`source_chat.py:85`、`chat.py:33`

---

## 2. SurfSense（本地桌面 + opencode 侧车的 agent 化问答）

### 2.1 检索模式：单一混合检索函数；「点查 vs 全读」由 Basic/Agentic 两种引擎区分

- 只有一个检索入口 `retrieve()`：FTS5 BM25 关键词腿 + sqlite-vec 近邻腿，各取 20 个候选，按 `w*semantic + (1-w)*keyword` 融合（bge-small 的 `semantic_weight=0.65`），取 top 5，**没有 reranker**。【源码】`shared/search.py:17`、`:35-85`、`:199-251`；【文档】`docs/architecture/search.md`
- 关键词腿不是纯 BM25 排序：它按「命中查询词的比例」打分，好让这条腿在没真命中时**弃权**（否则一个停用词命中也会满票）。【源码】`shared/search.py:111-123`；【文档】`search.md` 第 2 步
- **不做查询分类**。Basic（Q&A）线程每轮固定流程：用整句用户消息检索 → 拼 excerpt 上下文 → 生成；Agentic 线程则把检索交给模型自己决定调不调 `search_sources` 工具。【源码】`modules/chat/router.py:292`；`modules/agent/tool_endpoint/search_sources.py:31-51`；【文档】`docs/architecture/chat.md`、`agent.md`
- 「点查 vs 长文」的差别体现在**上下文形态**而不是分类器：Basic 给的是 `view="excerpt"` 的片段（提示词明说「不是整篇源」）；Agentic 额外拥有线程文件夹（源文本落盘），可以 grep / 读整篇，读文档有分页参数。【源码】`modules/chat/prompt.py:9-14`；【文档】`agent.md:1`（「reads a folder … with its own tools」）、`read_document.py:24-40`
- 长文总结**不在问答链路里做 map-reduce**：它属于 Studio（独立 job），整篇文档各自按预算均分、超预算时每篇取「与提示词最相关的一段」或取开头，额度 24,000 字符。【文档】`docs/architecture/studio.md#Grounding`；【源码】`worker/studio/shared/gather.py`

### 2.2 引用/接地：有明确的后校验（重写 + 丢弃编造编号）

- 三段式：① 检索结果按 `[n]` 编号、按文档分组塞进 `<retrieved_context>`，且**回答前先发一帧 `citation-catalog`**，让前端在 token 到达时就能解析 `[n]`；② 模型只写 `[n]`；③ 流结束后 `resolve_citations()` 把 `[n]` 重写成 `[citation:<chunk_id>]`，**编号不在本轮目录里的直接删掉**，代码块内的 `[n]` 保持字面量。【源码】`modules/chat/prompt.py:88-142`、`:145-189`；【文档】`chat.md#Citations`
- 防注入是显式做的：chunk 文本里的 `<source>/<document>/<retrieved_context>` 标签先被剥掉，文档标题按属性转义，避免源材料伪造引用块。【源码】`prompt.py:47-51`、`:192-194`
- Agent 线程的引用**不解析模型输出**，而是从「工具调用记录」反推：扫本会话 `search_sources` 工具的成功输出，读出其中被标注的 chunk id 集合，再回库取 document/行号；模型写了别的编号也不认。【源码】`modules/agent/agent_threads/citations.py:20-31`、`:34-60`
- 工具输出本身也带引用标签：每段 passage 前面写 `<passage cite="[chunk_id]" source=… lines=…>`，模型被要求「照抄这个标签」。【源码】`tool_endpoint/search_sources.py:80-91`、`passage_label.py:13-22`

### 2.3 工作流/状态机：Basic 是固定管线，Agentic 是外部 agent 循环；状态显式建模

- Basic 一轮固定 7 步：解析/校验（scope、模型、embedding 文件）→ 判图片能力 → 拼上下文 → 占用模型 → **先落用户轮 + 空助手轮** → 起 run 并跟随 → 结束后解析引用、写回回复与结束原因。【文档】`chat.md#The stream`
- 状态机是「run + ending」两层：run 有 `queued（含排队位次）/ running / needs-approval`；每轮结束有 `completed / failed(error.kind) / stopped / interrupted`，启动时把没有 `completed_at` 的轮次统一判成 `interrupted`。【源码】`modules/chat/runs/run.py:23-31`、`:52-66`；【文档】`chat.md#Runs`、`#How a turn ends`
- Agentic 把 turn 交给 opencode（2.1.2）跑，自己只做「转发事件 → 帧」：`accepted / delta / reasoning / agent-step / permission-request / permission-replied / completed / error`；工具有「等用户批准」这一等，批准被拒可以让整轮无 idle 结束。【源码】`modules/agent/agent_threads/turn_frames.py:1-26`、`:46-73`；【文档】`chat.md#Agent threads`
- 降级是**分类 + 保留现场**：错误按异常类型/HTTP 状态/provider 分成 15 类用户话术；失败轮保留（含原因），`retry_of` 在同一事务里删掉失败的那对消息再重发；无文本的失败轮在拼历史时连问题一起跳过，避免「两个问题连着」。【文档】`chat.md#How a turn ends`、`#Retry`；【源码】`modules/chat/errors.py`

### 2.4 学习功能：闪卡/测验是 Studio 的产物，进度独立于问答

- Studio 共 12 种格式，其中有 `flashcards`（≤20 张，JSON schema 约束）与 `quiz`（≤10 题，必须 4 选项且答案在选项内）；生成走 Huey `studio_job` 队列，产物被**当成普通文档切块入库，因而可被检索、可被引用**。【文档】`studio.md#Formats`、`#The job seam`；【源码】`modules/artifacts/formats.py:47-51`
- 学习进度存在 artifact 的 metadata 里，按 `generation` 绑定：闪卡状态是 `{generation, marks: {卡号: "good"|"again"}, order[]}`，另有洗牌/重置；测验有 `answer / skip / retake` 三个动作。**没有任何间隔重复算法**（没有 ease/interval/下次复习时间）。【源码】`modules/artifacts/flashcard_progress.py:13-120`、`modules/artifacts/router.py:250-290`
- 与主链路的关系：**挂在 agent 工具上**（`surfsense_create_artifact`）或独立 REST 创建，二者走同一入口；问答不感知学习状态。【文档】`studio.md#The job seam`

### 2.5 流式与任务：SSE 有帧号 + Last-Event-ID 重放，可断线续看

- 帧格式 `id: <seq>\ndata: {json}\n\n`，最后一个 run 发 `data: [DONE]\n\n`；帧被 run 保存在内存列表里，`GET .../run?after=N`（或 `Last-Event-ID`）先回放再实时跟；连续同类文本帧对追帧者合并成一帧，编号取最后一帧。【源码】`modules/chat/runs/run.py:48-51`、`:83-99`、`:113-127`；`runs/router.py:16-36`
- run 与窗口解耦：挂断只丢跟随者，run 继续；run 只在回复落库后才出内存（此后请求 404，让前端读已存的 turns）；另有每 5 秒把「已生成文本 + 已解析引用」写回助手轮的 live save。【文档】`chat.md#Runs`；【源码】`runs/live_text.py`
- 长任务：Studio 走 `studio_job`（Huey，`retries=1`）+ 文档状态 `pending→processing→ready/failed/cancelled`，可取消、可 Regenerate；MVP 里 chat 与 agent 不排队（远程模型），本地模型走 admission 队列（`queued` + 位次）。【文档】`studio.md#Jobs`、`chat.md#The stream`

### 2.6 上下文管理：四份预算切一个窗口，历史滑动窗口 + 25% 余量

- 一个窗口四份账：system 400、excerpts 2400、question 1024、**答案预留 1024 先扣**，剩下的才给历史（窗口未知则回退 3000 且不设 `max_tokens`）。【源码】`modules/chat/budget.py:22-70`
- 历史是滑动窗口：system 与新用户消息钉住，历史从「上一次的起点」开始，超出预算就保留「最新若干个完整问答对」并只占预算的 75%，把起点记到线程上，避免每轮都挪动前缀（本地 llama-server 只在第一个变化 token 之前复用 prompt）。【文档】`chat.md#Message assembly`
- 提示词按「先 system 后内容」排布，且**把每轮会变的内容放在消息末尾**（摘要在用户消息里、问题带标签），为的是 prefix cache；这属于显式设计决策（ADR-0049）。【文档】`chat.md#Grounding shape`、`docs/adr/0049-prompts-grow-at-the-end.md`（文档内引用）
- 图片单独定价：历史裁剪按 1400 token/张，拒收按 256/张（Gemma 3 的固定成本）双阈值。【源码】`budget.py:40-58`、`:95-105`

---

## 3. AnythingLLM（RAG 工作区 + Agent Flows 节点编排）

### 3.1 检索模式：无分类器；模式是工作区/请求级开关

- 请求模式 `automatic | chat | query` 由工作区设置或请求参数决定，默认 `automatic`；`query` 是「只用文档回答」——没有命中上下文就直接回固定拒答话术，不调模型；`chat` 允许在无命中时自由回答。【源码】`server/utils/chats/stream.js:22`、`:28`、`:109-121`、`:242-247`
- `automatic` 与检索策略无关，它服务的是**模型路由**（routed workspace 会给 `modelRouteNotification` 帧，并禁用推理档位）。【源码】`stream.js:29-35`、`:95-100`
- 检索参数是工作区级的三个旋钮：`topN`（默认 4）、`similarityThreshold`、`vectorSearchMode === "rerank"`（可选重排）。【源码】`server/utils/chats/apiChatHandler.js:356-367`、`:388`
- 长文没有 map-reduce：需要整篇时用「pin 文档」把全文直接注入上下文（受 `promptWindowLimit()` 约束，由 `DocumentManager.pinnedDocs()` 按 token 截断）。【源码】`stream.js:150-171`

### 3.2 引用/接地：没有行内引用，引用 = 检索结果随消息返回

- 生成侧**不要求行内标记**：默认系统提示词只说「根据对话、相关上下文和追问作答」，没有 `[n]` 之类约定。【源码】`server/models/systemSettings.js:39-41`、`server/utils/AiProviders/anthropic/index.js:179-201`（上下文以 `[CONTEXT i]: … [END CONTEXT i]` 拼进 system）
- 引用是**检索结果的绑定**：每条回复把命中 chunk 的 metadata（正文截断到 1,000 字符）放进 `sources` 字段返回并落库；前端展示「来源」而不是行内角标。【源码】`apiChatHandler.js:345-355`、`stream.js:377-392`
- 另有一个「上下文回填」策略：本轮命中不足 `nDocs` 时，从历史回复的 sources 里取未重复的旧片段补进 `contextTexts`，但**不进 `sources`**——注释说明这是为了不让用户看到「看似不相关却被引用」的文档。【源码】`server/utils/helpers/chat/index.js:443-490`

### 3.3 工作流/状态机：两种编排，都是「线性/循环」而不是图

- **Agent Flows**：一份 `flow.config.steps` 线性数组，4 种节点 `start / apiCall / llmInstruction / webScraping`；变量替换 `{{}}`、结果写回指定变量、`directOutput` 直接短路输出、任一步抛错就 `break`（无分支、无并行、无重试）。【源码】`server/utils/agentFlows/executor.js:209-300`、`agentFlows/flowTypes.js:1-85`
- **Agent**：AIbitat 多 agent 循环，函数/插件即工具（`rag-memory`、`web-browsing`、`sql-agent`、`summarize`…），有轮数上限（实例默认 100，通道默认 10）与工具重排（`ToolReranker`）在每轮挑函数。【源码】`server/utils/agents/aibitat/index.js:100-120`、`:648-649`、`:929-931`、`plugins/memory.js:1-40`
- 失败处理：流里发 `abort` 帧收尾；没有 checkpoint、没有「失败轮重建」的概念，重试就是重新发一次请求。【源码】`stream.js:81-90`、`:213-216`

### 3.4 学习功能：没有

- 全仓 grep `flashcard|quiz|spaced repetition` 在 `server/` 与 `locales/en/common.js` 零命中；与学习最接近的是 `memory`（长期记忆）与 `summarize`（总结插件）两个 agent 工具。【源码】grep 结果；`plugins/summarize.js`

### 3.5 流式与任务：SSE 只有 `data:` 行，无序号无重放

- `writeResponseChunk` 统一写 `data: {json}\n\n`；chunk 类型 `textResponse / textResponseChunk / finalizeResponseStream / abort / promptChatId / modelRouteNotification`；写入前判 `writableEnded || destroyed`，客户端断开会直接丢弃后续 chunk（只在服务端侧停止 provider）。【源码】`server/utils/helpers/chat/responses.js:354-361`、`stream.js:24-95`
- 没有帧号、没有 `Last-Event-ID`，也没有把正在生成的回复独立成后台任务（长任务另有 scheduled jobs 插件，与问答无关）。

### 3.6 上下文管理：tiktoken 压缩器 + 三档配额

- `messageStringCompressor`：先算整条 prompt，若离窗口只差 600 token 就不压；用户提示词可独占 80% 窗口（`cannonball` 截断）；system 超出配额同样截断；**历史永远优先压缩**，超预算时至少保住最近 3 组问答，按 `llm.limits.history` 逐对累加。【源码】`server/utils/helpers/chat/index.js:227-330`
- 历史条数另有独立上限（`workspace.openAiHistory`，默认 20，在取库时就限制）。【源码】`stream.js:105`、`chats/index.js:90-111`

---

## 4. NotebookLM 官方公开说明（只写官方写了什么）

- 引用的定义与交互：回答使用**源材料里的直接引文、文本和图片作为引用（citations）**，用于核对回答准确性；悬停引用可见完整引文，点选引用可跳回原文位置看上下文。【官方】[Use chat in Gemini Notebook](https://support.google.com/notebooklm/answer/16179559)
- 只允许从源作答： 「Chat responses … only use data from your sources」；要求它做创造性改写可能得到「can't answer this question」。【官方】同上
- 源的选择：可以逐条勾选「模型回答时应该用哪些 source」。【官方】同上
- 回答风格与长度是**用户显式选**的两组设置（Default / Learning Guide / Custom；响应长度），不是系统按问题自动分类。【官方】同上
- Agentic 能力（官方标为实验性）：联网检索、跑代码、生成可下载文件/图表/图片；回答前可展开「thinking steps」；生成过程中可 Stop 后改写问题或 Keep generating。【官方】同上
- 学习产物：把来源转成「学习指南、简报、音频概览、思维导图等」，并称聊天回答带「clear in-line citations」。【官方】[Learn about Gemini Notebook](https://support.google.com/notebooklm/answer/16164461)
- 闪卡与测验：在 Studio 面板生成，**后台生成**（可继续在笔记本里操作）；可调难度（easy/medium/hard）与提示词；可选题量（fewer/standard/more）；「Explain」看解释；闪卡可标「Got it! / Missed it!」，**进度会被记住并可回来续学**；结束时给结果，可 review 或 retake，闪卡还能选「相同卡片 / 全部卡片 / 只练答错的」；控件含洗牌、删卡、重来、导出 CSV；测验有 Hint。【官方】[Generate Flashcards or Quizzes in NotebookLM](https://support.google.com/notebooklm/answer/16958963)
- 命名变化：上述 URL 现重定向到 `support.google.com/gemininotebook/…`，页头已是「Gemini Notebook Help」——即产品页已按 Gemini Notebook 呈现（截图/标题证据）。【官方】页面本身
- **官方没有披露**：检索是否分「点查/总结」两路、是否做查询重写或多步检索、引用是否经过后校验、长文档用的是分段还是层级摘要、Streaming 帧格式与任务是否 job 化。这些属于实现细节，本文不对 NotebookLM 的内部机制下结论。【未证实】

---

## 5. 共性模式与差异

| 维度 | Open Notebook | SurfSense | AnythingLLM | NotebookLM（官方口径） |
|---|---|---|---|---|
| 检索模式 | 用户选 text/vector；Ask 由 LLM 生成 ≤5 条检索再扇出；无分类器 | 单一混合检索（BM25+向量，0.65 权重）；Basic 固定检索、Agentic 由模型决定调工具 | 固定相似度检索 + 可选 rerank；`query` 模式=只用文档、无命中即拒答；无分类器 | 只从源作答；源可逐条勾选；风格/长度由用户选；检索策略未披露 |
| 长文策略 | 无 map-reduce；token 预算内截断 + chunk 检索 | 无 map-reduce；Basic 只给 excerpt；整篇读取交给 agent 的文件夹工具；总结归 Studio job | 无 map-reduce；pin 文档整篇注入（按窗口截断） | 未披露 |
| 引用生成 | 提示词让模型写 `[document_id]`，无服务端校验 | 检索侧编号 + 模型写 `[n]` + **服务端重写/丢弃编造编号**；agent 侧从工具输出反推 | 无行内引用；sources 字段随消息返回 | 直接引文/文本/图片作为 citation；悬停看全文、点选回原文 |
| 引用校验 | 无 | 有（`resolve_citations`，含代码块豁免） | 无（靠 sources 绑定） | 未披露是否有后校验 |
| 状态机 | LangGraph 3 节点 / 1 节点；失败即抛，不重试 | run 状态机 + ending 四态 + 固定 7 步管线；agent 有批准等待 | AIbitat 循环（≤100 轮）；Agent Flows 线性数组 | 「thinking steps」可见；内部编排未披露 |
| 学习功能 | 无闪卡/测验；有 transformation→insight、播客 | 闪卡/测验作为 Studio 产物，进度存 artifact metadata，无间隔重复算法 | 无 | 闪卡/测验 + 进度记忆 + 只练错题 + CSV 导出 |
| 任务模型 | 问答同步；长任务 surreal-commands + 轮询 | run 在内存、帧可重放（Last-Event-ID）；Studio 走 Huey job | 问答同步；无重放 | 产物「后台生成，可继续操作」；其余未披露 |
| 上下文管理 | tiktoken 预算 + 二分截断 + insight 留 20% | 四份配额 + 滑动窗口 75% + 答案预留 | tiktoken 压缩器 + 用户提示词可占 80% + 保底最近 3 轮 | 未披露 |

差异归纳（【推断】，基于上表）：三者都把「检索」做成**一个函数**，差别在**谁决定调它**——Open Notebook 由用户选入口、SurfSense 由用户选引擎（Basic 固定 / Agentic 模型自主）、AnythingLLM 由工作区模式定；**只有 SurfSense 把引用校验做成了服务端的一步**；**只有 SurfSense 的流有帧号与重放**；**学习功能全部与问答链路解耦**，做成「基于源材料生成产物 + 产物自身带进度」的独立管线。

---

## 6. 对本项目的可迁移点（只写模式与代价）

1. **「检索策略」与「是否检索」分开建模**：Open Notebook 把「要不要检索、检索几条」交给一个结构化输出节点（strategy），SurfSense 把它交给「线程引擎」这个显式开关。代价：多一次模型调用（Open Notebook 的 strategy 节点）或需要用户理解两种模式（SurfSense）；收益是链路可控、可评测。
2. **引用做后校验，而不是只写提示词**：SurfSense 的 `[n] → [citation:chunk_id]` 重写 + 丢弃编造编号 + 代码块豁免，是低成本、可测试的一步。代价：要维护「本轮可引用集合」（编号目录），并在流式场景下先发目录帧。
3. **流式帧带序号 + 可重放**：`id: seq` + `after/Last-Event-ID` + 内存帧列表，让「关页面/换线程/断线」不丢回复；代价是 run 要在进程内存里持有全量帧（须有上限或落盘策略），并接受单进程假设。
4. **先落用户轮与空助手轮，再生成**：让失败/中断也有稳定 id 可展示、可重试（`retry_of` 同事务替换），避免「失败即丢问题」。
5. **上下文预算显式分账**：把 system / 检索片段 / 问题 / 答案预留拆成四个常量，历史只吃余量，并在超预算时保留「完整问答对」而不是裁到边界——代价是要按模型窗口取值，窗口未知时要有明确回退。
6. **学习功能走独立管线**：产物生成（闪卡/测验/摘要）做成后台 job、产物入库可检索可引用，进度按「产物 + 生成批次」存；代价是与问答完全解耦后，需要注意产物进检索后的**自引用/污染**（SurfSense 靠 `view="excerpt"` 与 scope 控制）。
7. **落地顺序建议（模式层面）**：先做「引用校验 + 帧序号」这两件低风险、可测的事，再决定检索策略是「LLM 规划」还是「用户选引擎」，最后才动学习产物管线。

---

## 7. 未证实与未覆盖

- 【未证实】NotebookLM 的检索/引用实现细节（是否 chunk 级检索、是否查询重写、引用是否后校验、长文是否分段/层级摘要、流式协议、任务是否 job 化）——官方帮助页只讲行为，不讲实现。
- 【未证实 / 未追完】Open Notebook 前端在「模型引用了不存在的 document id」时的具体表现：只读到解析与渲染函数，未追到点击回调的最终容错分支。
- 【未证实】SurfSense 闪卡 `good/again` 标记是否有隐藏的排序/间隔逻辑：`flashcard_progress.py` 只存 marks 与 order，UI 侧排序未读。
- 【未证实】AnythingLLM `automatic` 模式是否存在除模型路由之外的隐藏语义：只追到路由与通知帧，未逐分支核对全部 chat 路径。
- 【未覆盖】RAGFlow、Dify 本轮未读（以 SurfSense、AnythingLLM 覆盖同类问题）；NotebookLM 只读帮助页，没有读其前端/协议。
- 【局限】SurfSense 快照的架构（opencode 侧车）与网络上的旧文章差异很大；结论只对本文所列提交成立。
