# 资料问答的查询改写/拆解与检索编排：框架官方文档调研

> 调研时间 2026-11-23。只读一手来源：各框架官方文档站、官方仓库源码、Google 官方帮助页；未运行任何框架，未改本仓库代码。
> 相邻调研（同批产出，覆盖开源产品实现而非框架文档）：`docs/research-retrieval-oss.md`。
>
> **证据口径**：`[文档]`＝官方文档原文；`[源码]`＝官方仓库源码；`[推断]`＝我基于上述材料的解释，非作者明示。每条后附 URL 或 `路径:行号`。
> 读取的版本：LlamaIndex `llama-index-core` main 分支；LangChain `langchain_classic` master 分支 + docs.langchain.com 当前版；Dify zh-hans 自托管文档；RAGFlow docs 当前版（`ragflow.io/docs/`）；NotebookLM 帮助页（现已改名 Gemini Notebook，域名 `support.google.com/gemininotebook`）。

---

## 1. 四种预检索多查询模式

### 1.1 Multi-query（一次生成多条改写，各检索一次）

**机制**：一条问题 → 一次 LLM 调用生成 N 条改写 → 每条各检索 → 去重合并。

- LangChain `MultiQueryRetriever`：默认 prompt 要求 "generate 3 different versions of the given user question"，`include_original=False`（原问题默认不进检索列表），合并只做 `_unique_documents` 去重，**不重排、不重打分**（`libs/langchain/langchain_classic/retrievers/multi_query.py:37-46`、`:51-63`、`:230`，https://raw.githubusercontent.com/langchain-ai/langchain/master/libs/langchain/langchain_classic/retrievers/multi_query.py ）。同步路径 `for query in queries` 串行（`:203-215`），异步路径 `asyncio.gather` 并行（`:159-168`）。
- LlamaIndex 的等价物是 `QueryFusionRetriever`：`num_queries=4` 且**含原问题**（LLM 只生成 3 条，`fusion_retriever.py:41`、`:85-94`）；融合方式四选一 `reciprocal_rerank / relative_score / dist_based_score / simple`（`retrievers/fusion_retriever.py:24-31`）。
- 官方文档不给这个模式的名字与数字：LangChain 把它写在 "Transform the query" 一节，用结构化输出生成 1–3 条再"run a search for each, then merge"（https://docs.langchain.com/oss/python/langchain/retrieval-optimization.md#transform-the-query ）。

**多付出什么**：1 次模型调用（生成的是一次性的查询列表）+ 检索次数 ×N。
**延迟**：检索侧线性增长，异步实现墙钟约等于一次检索；同步实现 ×N。文档给的是定性（`[推断]`）。**适用问法**：用户措辞与语料措辞不一致、单次检索漏召回——LangChain 的症状表原话是 "Relevant documents are missed when phrased differently than the question" → "Transform the query"（同上，`#choose-a-technique`）。
**不适用**：agent 每轮自己已经在改写时收益低。LangChain 原文："An agent already rewrites queries to some degree… Query transformation is most useful when you retrieve once per turn, as in a two-step RAG chain, or when a single search misses relevant documents."（同上 TIP）。

### 1.2 Query decomposition（拆子问题）

**机制**：分两档，官方文档明确区分（https://developers.llamaindex.ai/python/framework/optimizing/advanced_retrieval/query_transformations/ ）：单步 `DecomposeQueryTransform`（拆成一条更易检索的问法）、多步 `StepDecomposeQueryTransform` + `MultiStepQueryEngine`（拆一条、检索、拿回答再拆下一条，顺序推进）。

- `SubQuestionQueryEngine`：一次 LLM 调用（`LLMQuestionGenerator`）生成 k 个子问题**并指到具体 query engine 工具**，随后每个子问题独立跑一次"检索 + 回答"（`use_async` 时并行），最后再一次 synthesize 汇总（`query_engine/sub_question_query_engine.py:134-172`）。**调用数 = 1 + k + 1**。
- 官方 notebook 里有一次运行记录（3 个子问题）：总 66.49 s；每个 `RETRIEVE` 0.23/0.27/0.26 s；第一个子问题 `LLM` 62.11 s，另两个 2.18/1.27 s；最终 `SYNTHESIZE` LLM 1.88 s（https://developers.llamaindex.ai/python/examples/query_engine/sub_question_query_engine/ ）。→ **检索耗时占比极小，延迟由 LLM 决定**。`[文档]` 但只是 2024-01-28 一次 notebook 输出，硬件与模型未标注，不可当基准。

**适用问法**：多实体、多来源、比较型（"这三个阶段有什么不同"）。RAGFlow 官方把这类问题指给 Agentic 模式，理由正是 "comparisons and questions that require several retrieval steps"（https://ragflow.io/docs/chat_configuration ）。
**不适用**：答案集中在一处；子答案之间矛盾时，最终汇总会把矛盾抹平成一段通顺文字（`[推断]`）。

### 1.3 Step-back prompting

**机制**：先问一个更抽象的问题（"背后的一般原理/前提"），用抽象结论 + 原问题一起检索。

**一手事实**：LlamaIndex 的 `query_transform` 包只导出 `HyDEQueryTransform / DecomposeQueryTransform / StepDecomposeQueryTransform` 三个（`llama_index/core/indices/query/query_transform/__init__.py`），`base.py` 另有两个 `Identity`、`ImageOutput`（`:76、:213`）；LangChain 侧我读到的是 `MultiQueryRetriever`、`SelfQueryRetriever`、`HypotheticalDocumentEmbedder`，没有 step-back 组件（`langchain_classic/chains/hyde/base.py`）。→ **在这两个框架里它是"一段 prompt"，不是模块**，需要自己写。
**多付出什么**：1 次模型调用（+ 若单独再检索一次，则多一次往返）。
**延迟**：与 multi-query 同量级（+1 次 LLM），文档无数值（`[推断]`）。
**适用问法**：问得过于具体/术语化，而语料里只有一般性论述；"这道题为什么这么解"这类教学问题（`[推断]`）。
**不适用**：查精确数字、条款、人名——抽象化会丢掉检索需要的字面锚点。
**定位引用**：Zheng et al., *Take a Step Back*, arXiv:2310.06117（仅定位，本文不展开结论）。

### 1.4 HyDE

**机制**：先让 LLM 写一段"假设答案"，拿它的向量去检索，而不是原问题的向量。

- LlamaIndex `HyDEQueryTransform(include_original=True)`：默认把原问题也作为附加的 embedding string（`indices/query/query_transform/base.py:96-140`），用 `TransformQueryEngine` 包在查询引擎外层。
- LangChain `HypotheticalDocumentEmbedder`：docstring 写 "Generate hypothetical document for query, and then embed that"，多条假设文档的向量取均值 `np.mean(axis=0)`（`combine_embeddings`），再与原 query 向量平均（`embed_query` 后半段）（https://raw.githubusercontent.com/langchain-ai/langchain/master/libs/langchain/langchain_classic/chains/hyde/base.py ）。

**多付出什么**：1 次模型调用；检索次数不变（仍是 1 次）。
**延迟**：+1 次 LLM，检索不变（`[推断]`）。
**适用问法**：零样本；提问文体与语料文体差异大（问答口吻 vs 教材陈述）。
**不适用**：表格、代码、精确条款——假设答案会引入语料里不存在的事实，且**它生成的文本不是证据**，引用型产品拿不到可回溯的切片（`[推断]`）。

### 1.5 另两类官方提供的"改写/收窄"（不算多查询，但常被混在一起）

- **Self-query（查询结构化）**：LangChain `SelfQueryRetriever` 用 LLM 把自然语言问题转成"向量检索串 + 结构化过滤条件"，再由 `structured_query_translator` 翻译成具体向量库的过滤语法；需要你提供字段说明（`AttributeInfo`），`use_original_query=False` 表示用改写后的查询而不是原问句（`langchain_classic/retrievers/self_query/base.py:237-258`）。多付出：1 次 LLM（`query_constructor`）。适合"只看第 3 章""只要 2024 年之后的文档"这类**范围性限定**，也是资料问答里"按文档/页码过滤"的现成落点。
- **按对话历史改写（多轮）**：RAGFlow 的 `Multi-Turn Optimization`——"use conversation history when refining the current retrieval query… helps with follow-up questions that omit a name or refer to an earlier topic"；同页还有 `Keyword Analysis`（抽关键词辅助检索，适合产品名/术语/编号）与 `Cross-Language Search`（https://ragflow.io/docs/chat_configuration ）。多付出：1 次 LLM（改写当前查询）。
- **检索前收窄**：Dify 知识库/节点级"元数据过滤"（手动或自动），文档未说明自动模式由什么产生过滤条件（https://docs.dify.ai/zh-hans/guides/workflow/node/knowledge-retrieval.md ）。

---

## 2. 预检索与 Agentic RAG 的边界：四家官方怎么写的

### 2.1 各家自己的分类

| 框架 | 官方分类/措辞 | 原文要点（可引用） | 出处 |
|---|---|---|---|
| LangChain | 2-Step RAG / Agentic RAG / Hybrid | 2-Step："Retrieval always happens before generation. Simple and predictable"，Control 高、Flexibility 低、Latency "Fast"；Agentic："An LLM-powered agent decides when and how to retrieve during reasoning"，Control 低、Flexibility 高、Latency "Variable"；Hybrid："Combines characteristics of both approaches with validation steps"，介于两者之间 | https://docs.langchain.com/oss/python/langchain/retrieval |
| LangChain（更直接的边界话） | — | "An agent already rewrites queries to some degree… Query transformation is most useful when you retrieve once per turn, as in a two-step RAG chain" | https://docs.langchain.com/oss/python/langchain/retrieval-optimization.md |
| LlamaIndex | Simpler Agentic Strategies vs Data Agents | Routing、Query Transformations、Sub Question Query Engine 属于"更简单的 agentic 策略"（"A lot of modules… are already agentic in nature in that they use LLMs for decision making"）；Data Agents 才是"full agent loop… on top of existing RAG query engines as tools" | https://developers.llamaindex.ai/python/framework/optimizing/agentic_strategies/agentic_strategies/ |
| Dify | 知识检索节点 vs Agent 节点 | 检索节点是确定性节点：查询来自上游变量，输出 `result`（分段数组）；Agent 节点 "gives your LLM autonomous control over tools… iteratively decide which tools to use and when"，Max Iterations 官方建议"简单 3–5，复杂研究 10–15" | https://docs.dify.ai/zh-hans/guides/workflow/node/knowledge-retrieval.md 、https://docs.dify.ai/en/self-host/use-dify/nodes/agent.md |
| RAGFlow | 同一 Chat 内按问题切换 Naive / Agentic | 菜单里选："Naive for straightforward factual questions… Agentic for questions requiring investigation, comparisons, or evidence across several documents"；"Agentic mode… can take longer than Naive mode" | https://ragflow.io/docs/chat_configuration |

补充：RAGFlow 的用例页把同一判断落成一句话——比较型问题"requires evidence from several papers and multiple retrieval steps"，所以用 Agentic，并提醒 "Allow more time than for a direct factual lookup in Naive mode"（https://ragflow.io/docs/use_cases ）。

### 2.2 有没有"先检索一次兜底 + 工具补搜"的混合模式

文档里能指到的三处，形态各不相同：

1. **默认路径检索 + 显式开关补搜（RAGFlow）**：数据集检索是默认路径，联网是用户按问题打开的补充——"Web search **supplements** the datasets selected for the Chat"，控件仅在配置了 provider 后出现（https://ragflow.io/docs/chat_configuration#configure-web-search ）。
2. **先检索再生成 + agentic 能力（NotebookLM / Gemini Notebook）**："Gemini Notebook retrieves the most relevant information based on your question first, then builds a response with this information"；同时它又有 agentic 能力（联网、跑代码、生成文件）（https://support.google.com/gemininotebook/answer/16164461 、https://support.google.com/gemininotebook/answer/16179559 ）——**但帮助页没有写这两条路径的先后与触发条件**（见 §4）。
3. **2-step + 校验循环（LangChain）**：Hybrid 被定义为 2-step 加"query enhancement / retrieval validation / answer validation"；LangGraph 教程给出具体图：检索 → `grade_documents` 判相关 → 不相关就 `rewrite_question` → 回到 `generate_query_or_respond`（https://docs.langchain.com/oss/python/langgraph/agentic-rag ）。注意这是"检索后自评 + 改写重查"，不是"预检索兜底"。

**结论（据以上材料）**：四家官方文档都没有提供"先兜底检索、失败再交给 agent"的**模板或开关**；能引用的只有产品行为（RAGFlow 的 web search 补充、NotebookLM 的先检索后回答）和 LangChain 的 2-step+校验定义。

### 2.3 谁决定查询

| 形态 | 谁决定检索什么 | 官方代表 | 调用/往返 |
|---|---|---|---|
| 预检索改写 | 改写器（一次 LLM 调用，固定在生成前） | LangChain `MultiQueryRetriever`、LlamaIndex `QueryFusionRetriever` | 1 次 LLM + N 次检索 |
| 预检索拆解 | 拆解器（生成器一次产出 k 条并指定数据源） | LlamaIndex `SubQuestionQueryEngine` | 1 + k + 1 次 LLM |
| 2-step 固定管线 | 上游节点/代码，不由模型决定调不调 | Dify 知识检索节点、RAGFlow Naive | 0 次额外决策 |
| Agentic | 模型在循环里决定调不调、调几次 | LlamaIndex Data Agents、Dify Agent 节点、RAGFlow Agentic、LangChain Agentic | 不确定，受 max iterations 约束 |
| 混合 | 默认走固定管线，校验失败或用户触发才进入循环 | LangChain Hybrid、RAGFlow（数据集 + web search） | 固定 + 条件追加 |

---

## 3. 引用/编号在动态检索下怎么保持稳定

### 3.1 三种官方做法（机制不同，稳定性来源也不同）

**(a) 渲染期编号——LlamaIndex `CitationQueryEngine`**
检索到的 node 在 `synthesize` 之前被**重新切成 citation chunk**（默认 `citation_chunk_size=512`、`overlap=20`），逐条打 `Source {n}:` 前缀，编号 = 该次提示里新切片数组的下标（`query_engine/citation_query_engine.py:154、375、445-470`）；prompt 要求 "cite the appropriate source(s) using their corresponding numbers"（同文件 `:92、:123`）。
→ 编号是**这一次答案内部**的编号：重排、重新切分、换 top-k 都会改变它，官方没有提供跨轮映射。

**(b) 模型侧引用区间——Anthropic citations（LangChain 官方文档收录）**
给模型 `document` / `search_result` 块并置 `"citations": {"enabled": True}`，返回的每段 text 带 `citations[].type="char_location"`、`document_index`、`document_title`、`start_char_index`、`end_char_index`、`cited_text`（https://docs.langchain.com/oss/python/integrations/chat/anthropic.md#citations ，示例在 `:911-931`）。
→ 引用不是编号，而是**指向原文的字符区间**，可以机器校验（转成你的切片 id、定位页码）。同一页还写明：`search_result` 块可以放在 **tool result** 里，因此 agentic 检索同样可被引用（`#in-tool-results-agentic-rag`，`:933-`）。

**(c) 产品侧展示编号**
Dify "引用与归属"：开启后"从关联知识库中提取内容的回复会显示**编号引用**，链接至原始文档和分段"（https://docs.dify.ai/zh-hans/guides/workflow/additional-features.md#引用与归属 ）；检索节点的 `result` 是"包含分段内容、元数据、标题等属性的文档分段数组"（https://docs.dify.ai/zh-hans/guides/workflow/node/knowledge-retrieval.md ）——**编号由前端从 result 派生**，不是模型输出。
RAGFlow：`Show citations` "Display references to source content in answers so users can inspect the supporting evidence"（https://ragflow.io/docs/chat_configuration ）。
NotebookLM：引用是"direct quotes, text, and images from your sources"，悬停看全文、点击跳回原文位置（https://support.google.com/gemininotebook/answer/16179559 ）。

### 3.2 能归纳出的做法

- 官方示例一律是"**每次答案现场编号 / 现场给区间**"，**没有**任何一家在文档里写跨轮稳定编号。要稳定只能自己维护"检索结果登记表"：检索后登记（分配内部 id + 文档/切片/页码），编号在渲染时由登记表投影；模型只输出指向登记项的东西（编号或区间）。`[推断]`
- "登记 + 后校验"在官方文档里的最近似形态就是 (b)：模型回的是可校验的字符区间，程序侧可以逐条核对 `cited_text` 是否真在原文里。
- LangChain 工具可以返回二元组 `(serialized_text, docs)`（`response_format="content_and_artifact"`，https://docs.langchain.com/oss/python/langchain/retrieval-optimization.md ）：给模型看文本、给程序留原始 docs。登记表挂在 artifact 上，不必从模型输出里反解。`[推断]`

---

## 4. NotebookLM 官方帮助页到底说了什么

**先说改名**：帮助中心与正文现在都写 **Gemini Notebook**（页面标题 `Learn about Gemini Notebook`、`Use chat in Gemini Notebook`）。旧域 `support.google.com/notebooklm/...` 仍可解析到同一批文章，正文已换成新名。

官方**唯一**描述"它怎么理解问题"的一句，在"为什么答不出来"这一节：

> "When your notebook contains many sources, Gemini Notebook **retrieves the most relevant information based on your question first, then builds a response with this information**. Try to rephrase your question to be clearer or more specific. A more specific question helps Gemini Notebook locate the most relevant pieces of information."
> —— https://support.google.com/gemininotebook/answer/16164461

其余公开事实（同一页与 chat 页）：

- 只用你上传的资料回答："Chat responses in Gemini Notebook only use data from your sources"；答不出的三类原因：安全标记、表述不清、资料里没有。
- 可以勾选"哪些源参与回答"：源过滤是**用户显式选择**，不是模型决定（`support.google.com/gemininotebook/answer/16179559`、`.../answer/16215270`）。
- 引用是直接引文（见 §3.1c）。
- 有 agentic 能力与"thinking steps"可展开看它在做什么，但**没有说明**展开的是什么步骤（`answer/16179559`）。
- **未公开**：查询改写、拆解、检索算法、检索次数、重排、延迟——帮助页一个字都没写。因此"NotebookLM 会不会改写问题"在官方文档层面是**未证实**，只能确认它是"先检索、后生成"。

---

## 5. 对照表

| 模式 | 谁决定查询 | 调用次数（相对 1 次基线） | 引用稳定性 | 典型产品/框架（官方文档可指） |
|---|---|---|---|---|
| 原样检索（2-step） | 代码/上游节点 | 0 额外 LLM | 一次答案内稳定，重检索即变 | Dify 知识检索节点、RAGFlow Naive |
| Self-query（结构化收窄） | 查询构造器（LLM 生成过滤条件） | +1 LLM | 编号规则不变，候选集变小 | LangChain `SelfQueryRetriever` |
| Multi-query | 改写器（固定 3–4 条） | +1 LLM，检索 ×N | 需绑定切片 id，合并后顺序不稳定 | LangChain `MultiQueryRetriever`、LlamaIndex `QueryFusionRetriever` |
| 拆解（子问题） | 拆解器（k 条 + 数据源分配） | +1 生成 +k 回答 +1 汇总 | 子答案本身是合成文本，引用要回溯到子检索的 sources | LlamaIndex `SubQuestionQueryEngine` |
| 多步拆解 | 拆解器逐轮，依赖上一轮回答 | +1 每轮 | 同上，且轮次越多越难回溯 | LlamaIndex `MultiStepQueryEngine` |
| Step-back | 模型（一次抽象提问） | +1 LLM（+可选 1 次检索） | 抽象结论不是证据，需回原问题检索 | 无现成组件，需自写 prompt |
| HyDE | 模型（假设答案） | +1 LLM，检索 1 次 | 假设文本不可引用，只能引用它召回的切片 | LlamaIndex `HyDEQueryTransform`、LangChain `HypotheticalDocumentEmbedder` |
| 检索后校验/改写循环 | 模型 + 打分器 | +2 每次循环（打分 + 改写） | 每次重查都会重排编号 | LangChain LangGraph agentic RAG 教程 |
| Agentic（工具即检索） | 模型 | 不确定，受 max iterations 约束 | 靠模型侧引用区间或工具 artifact 保底 | Dify Agent 节点、RAGFlow Agentic、LlamaIndex Data Agents |

延迟列（文档有数字才写）：拆解模式官方 notebook 实测 66.49 s／3 子问题（其中检索 0.23–0.27 s）；Dify 建议 Max Iterations 3–5（简单）／10–15（复杂）；RAGFlow 与 LangChain 只有定性描述（"can take longer"、"Fast" vs "Variable"）。

---

## 6. 未证实 / 未查到

1. **各家改写/拆解的实际线上行为**：Dify、RAGFlow、NotebookLM 均未公开检索算法与是否改写问题。RAGFlow 只有可配置项（Keyword Analysis、Multi-Turn Optimization、Cross-Language Search，见 https://ragflow.io/docs/chat_configuration ），Dify 只有"元数据自动过滤"这类检索前收窄。
2. **"多路召回"这个术语**：我没有在 RAGFlow 当前文档里读到名为"多路召回"的开关；等价能力由**混合检索权重**（"Keyword similarity weight… The vector weight is 1 - keyword weight"）、多数据集同时检索 + Rerank 候选池（默认 64，范围 64–256）承担。Dify 侧对应的是知识库"高质量索引"下的向量/全文/混合三种检索方式与权重（https://docs.dify.ai/en/self-host/use-dify/knowledge/create-knowledge/setting-indexing-methods.md ）。若别处有该术语页，本调研未覆盖。
3. **跨轮稳定编号**：四家官方文档都没有这种做法；"登记表 + 投影编号"是我基于 §3 材料的归纳，未见官方示例（`[推断]`）。
4. **Step-back 的框架支持**：只能确认"我读到的 LlamaIndex core / langchain_classic 里没有对应组件"；是否存在第三方包或 notebook 示例未逐一排查。
5. **延迟数字**：除 §1.2 那次 notebook 运行外，没有任何一家给出改写/拆解/agentic 的时延基准；表里的"多一次 LLM"是结构性推论，不是测量值。
6. **LlamaIndex "Routing"** 只读到分类名与一句描述，未深入 router 的选型建议（本次未取该页正文）。

## 7. 学术定位（不引用为结论）

Self-RAG（arXiv:2310.11511）、CRAG（Corrective RAG，arXiv:2401.15884）与 HyDE（arXiv:2212.10496）、Step-Back（arXiv:2310.06117）是上述模式的出处，本文只用它们定位"这是什么"，结论一律以框架官方文档与源码为准。
