# PDF 在上层应用里到底怎么被处理 · 调研

> 状态：一手来源调研，2026-11-26。回答一个问题：真实产品拿到一份 PDF，怎么把它做成可检索、可引用、可出题的东西。
> 方法：只采信官方文档、官方仓库源码、论文。每条给链接并标 `[官方]` / `[开源]` / `[论文]` / `[第三方]`。查不到写「未公开」。宣传语不写，只写机制。推测集中在 §6，与事实分开。
> 与 `docs/research/research-structure-chunking.md` 的分工：那份讲切分库的默认值和 PDF 结构从哪来，这份讲上层产品与解析服务的真实做法。两份结论一致，本篇补证据。

---

## 0. 结论（八条）

1. **页码是标配，标题层级不是。** 每家认真做引用的解析服务都保页码加坐标。标题层级是分层卖点：LlamaParse 给 1–6 级，Google Layout Parser 给 `heading-1..5`，Azure 给 `role=title / sectionHeading`，AWS 只到单层 `LAYOUT_SECTION_HEADER`。
2. **最反直觉的一条：版面模型不给层级。** Docling 官方写明，版面模型只判断「这块是章节标题」，每个标题都落到 level 1。层级要靠另外三样文本信号补，PDF 书签 → 标题编号 → 字号字重，该阶段默认关闭。
3. **所以「这是几级标题」的业界答案不是模型，是书签 + 编号 + 字号。** 三条都不需要重依赖。marker 的做法是对标题行高做 KMeans（`level_count=4`）。
4. **OCR 都不对全量页跑。** LlamaParse 只对没有文本层的页跑。Chunkr 的 `Auto` 同样只补缺文本层的页。PyMuPDF 官方 latest 文档说需要时自动用 RapidOCR 或 Tesseract，我们锁的 1.28.2 只有显式入口，这条差异本机已验证。云厂商把 OCR 融进抽取，没有开关。
5. **切分单位分两派。** 产品层按页或按整篇。解析服务给 element 或 block。RAG 框架再切一次，Bedrock 约 300 token 按句子边界，Azure 分 fixedSize 与 semantic，Google 走 `RagFileChunkingConfig`。
6. **AWS Bedrock 用切块换页码。** 官方写：不启用 chunking 就拿不到页码 metadata。这是唯一一家明确说页码与切块二选一。
7. **质量门只到置信度和表格告警。** Azure、AWS、Google、Reducto 给 confidence，LlamaParse 给表级 `parse_concerns`。没有一家公开讲人工校对流程。
8. **商业产品绝大多数不公开机制。** 唯一公开到引用机制的是 Claude：每页转图像、抽该页文本、按句子切分、引用给 1 起的页区间。其余产品只公开容量，Gemini 与 NotebookLM 连页数上限都不公布。

---

## 1. 第一层：面向用户的 AI 产品（表 1）

| 产品 | 输入限制 | OCR | 标题层级 | 页码 / 坐标 | 切分单位 | 质量门 |
|---|---|---|---|---|---|---|
| **ChatGPT** | 文档与演示 512 MB 每文件；文本类每文件 200 万 token（表格不计）；每 3 小时 80 个文件，免费版每天 3 个；Projects 按套餐 5 / 25 / 40 个文件。页数未公开 | 未公开 | 未公开 | 未公开 | 未公开 | 未公开 |
| **Claude** | 整请求 128 MB；每请求 600 页，上下文不足 1M token 时降为 100 页；标准 PDF、无密码 | 未公开（每页先转成图像，走视觉通道） | 未公开 | 保。引用带 1 起的页区间 | 把抽出的文本按句子切分再引用；另每页转一张图像 | 未公开 |
| **Gemini（Apps）** | 同一 prompt 最多 10 个文件；视频 2 GB，其他类型 100 MB；页数未公开 | 未公开 | 未公开 | 未公开 | 未公开 | 未公开 |
| **NotebookLM（Gemini Notebook）** | 每来源 50 万词或 200 MB；官方称无页数上限；免费版 50 个来源 | 未公开（只列了导入失败原因，如受版权保护） | 未公开 | 引用可点开跳到原文引句，但不声明页码 | 未公开 | 有降级规则：来源过短时整篇引用，不定位到具体引句 |
| **Perplexity** | 每文件 40 MB；Enterprise 单会话 30 个文件、每个 50 MB；Projects 1 万文件、5 GB、单文件 100 MB。页数未公开 | 未公开 | 未公开 | 未公开 | 未公开（只说长文件会抽取最重要部分） | 未公开 |
| **Kahoot**（第三方转述） | 60 MB、154 页 | 未公开 | 未公开 | 未公开 | 未公开 | 未公开 |
| **Quizlet / Wayground（Quizizz）** | 未公开 | 未公开 | 未公开 | 未公开 | 未公开 | 未公开 |

来源与读法：

- ChatGPT 上传限制 `[官方]` <https://help.openai.com/en/articles/8555545-uploading-files-and-audio-to-chatgpt>，原句 "Documents and presentations have a maximum size of 512 MB per file."、"Text and document files are capped at 2 million tokens per file."
- Claude PDF 支持 `[官方]` <https://platform.claude.com/docs/en/build-with-claude/pdf-support>，引用机制 `[官方]` <https://platform.claude.com/docs/en/build-with-claude/citations>。后者的原句是 "For PDFs: Citations include the page number range (1-indexed)." 与 "The API extracts text as described in PDF support and chunks it into sentences."
- Gemini Apps 附件上限 `[官方]` <https://support.google.com/gemini/answer/14903178>；NotebookLM 字数与大小 `[官方]` <https://support.google.com/gemininotebook/answer/16269187>，来源数与引用 `[官方]` <https://support.google.com/gemininotebook/answer/16215270>、<https://support.google.com/gemininotebook/answer/16179559>
- Perplexity 文件 `[官方]` <https://www.perplexity.ai/help-center/en/articles/10354807-file-uploads>，企业上限 `[官方]` <https://www.perplexity.ai/help-center/en/articles/12009761-enterprise-file-limits>
- Kahoot 的 60 MB / 154 页来自一所大学写的使用文档 `[第三方]` <https://docs.tlic.cmu.ac.th/cmu-kahoot/create/create>，Kahoot 官方帮助站未能取到正文，这一格属于转述，不是官方声明。
- Quizlet、Kahoot、Wayground 三家的帮助中心返回 Cloudflare 质询或空壳（403 / 202），本轮取不到正文，所以写未公开。

读法只有一句：产品层几乎不公开机制。把机制写进文档的只有 Claude 一家，它公开了「每页转图 + 抽文本 + 按句切分后再给页区间引用」这条链。其余产品只公开容量，不公开处理方式。

---

## 2. 第二层：文档解析基础设施（表 2）

| 服务 / 库 | 输入限制 | OCR | 抽不抽标题（深度） | 保不保页码 / 坐标 | 切分单位 | 质量门 | 许可 / 价格 |
|---|---|---|---|---|---|---|---|
| **LlamaParse** | 512 MB，默认 10,000 页（可选 `page_ranges`） | 自动，仅对无文本层的页 | 抽。`items[].type=heading` 带 `level` 1–6 | 都保。页数组带 `page_number`（1 起）；item 带 `bbox`（页面点，原点左上，含每框 `confidence`） | 每页 markdown / text / items，三套 | 表级 `parse_concerns`、`allowed_page_failure_ratio` | 1 / 3 / 10 / 25 信用点每页（Fast / Cost-effective / Agentic / Agentic Plus）；Fast 每千页 $1.50，Pro $1.25 |
| **Unstructured** | 见云端产品或自建 | `strategy` 四选一。`hi_res` 用 `detectron2_onnx` 版面模型；`auto` 对 PDF 默认走 `ocr_only` | 抽到 `Title` 元素，没有层级数字 | 都保。metadata 有 `page_number`、`coordinates`、`parent_id` | element（Title / NarrativeText / Table / ListItem …），再按 `by_title` 切块 | 无置信度字段 | 开源（Apache-2.0 核心）+ 商业 API |
| **Docling**（IBM） | 本地库，无服务端限制 | `do_ocr=True` 默认开；引擎需预装 Tesseract / EasyOCR / RapidOCR | 版面模型只给「是标题」；`SectionHeaderItem.level` 默认全 1，`HeadingHierarchyOptions` 默认关闭 | 都保。每个 item 有 `prov`（`page_no` + `bbox`），阅读顺序由 body 树顺序表达 | `DoclingDocument` 层级 + `HierarchicalChunker` / `HybridChunker` | 无 | MIT |
| **marker** | 本地库 | `mode=fast/balanced/vllm` 决定 OCR 与否；`no_ocr` 完全不走 VLM | 抽。`SectionHeader` block 加 `section_hierarchy`（1..n） | 都保。block 带 `polygon`；metadata 的 `table_of_contents` 带 `page_id` 与 `polygon` | `chunks` 输出格式（页内顶层 block 摊平） | `page_stats` 记录每页抽取方式 | 代码 Apache-2.0，权重 OpenRAIL-M（营收 500 万美元以下可商用） |
| **Azure AI Document Intelligence（Layout）** | S0 支持 2,000 页 / 500 MB；F0 只处理前 2 页 | 自动，无开关 | 抽。`paragraphs[].role` 为 `title` / `sectionHeading`；另有 `sections[]` 表达父子 | 都保。`pages[].pageNumber`、`words[].polygon`，跨页块用 `boundingRegions[].pageNumber` | 段落 / 行 / 字 / 表，带 `sections` | `words[].confidence`、`styles[].confidence` | 按页计费 |
| **AWS Textract（AnalyzeDocument + LAYOUT）** | 同步 10 MB 且 1 页；异步 500 MB 且 3,000 页 | 自动，无开关 | 抽到单层。`LAYOUT_TITLE`、`LAYOUT_SECTION_HEADER`、`LAYOUT_PAGE_NUMBER`，无 h1/h2 深度 | 都保。`Block.Page`、`Block.Geometry`（BoundingBox + Polygon） | Block 序列，隐含阅读顺序（左到右、上到下） | `Block.Confidence` 0–100 | 按页计费 |
| **Google Document AI** | Layout Parser 在线 20 MB / 15 页，批处理 1 GB / 500 页；Document OCR 在线 15 页、批处理 500 页 | 自动，可选原生数字 PDF 解析 | 只有 Layout Parser 抽。`textBlock.type` 为 `heading-1`–`heading-5`、`subtitle`、`paragraph`、`header`、`footer` | 都保。`Page.pageNumber`（1 起）、`boundingPoly.normalizedVertices`、`textAnchor` 字符偏移 | block / paragraph / line / token，block 可嵌套 | `Layout.confidence`、页级 `imageQualityScores` | 按页计费 |
| **Reducto** | 上传 100 MB，预签名 URL 5 GB，官网称无页数上限 | r-1 默认内置，无需开关 | 抽。block 类型含 `Title`、`Section Header` | 都保。block 带 `page`（输出页）与 `original_page`（源文件页），bbox 归一化到 0–1 | 内建 chunk，`chunk_mode` 可选 block / page / section / variable | `confidence` high/low 加 `parse_confidence` 0–1 | Parse r-1 每千页 $10，mini 每千页 $1，citations 另加每千页 $2 |
| **Chunkr** | base64 1 GB；软上限 2,000 页；任务 1 小时超时 | `ocr_strategy=All`（全页）或 `Auto`（只补缺文本层） | 抽。17 类 segment，含 `Title`、`PageHeader`、`PageFooter` | 都保。segment 带 `page_number` 与 `bbox`（像素，可除以页宽高归一化） | 内建 chunk，`target_length` 默认 4096，策略 `Layout` 或 `Page` | 未公开（无置信度字段） | 开源版 AGPL-3.0，云端另售 |

来源（上表逐行）：

- LlamaParse 响应格式 `[官方]` <https://developers.llamaindex.ai/llamaparse/parse/guides/response-format/>，限额 `[官方]` <https://developers.llamaindex.ai/llamaparse/general/limitations/>，OCR `[官方]` <https://developers.llamaindex.ai/llamaparse/parse/features/ocr-and-languages/>，分层与信用点 `[官方]` <https://developers.llamaindex.ai/llamaparse/parse/guides/tiers/>，价格 `[官方]` <https://www.llamaindex.ai/pricing>
- Unstructured 策略 `[官方]` <https://docs.unstructured.io/open-source/concepts/partitioning-strategies>，元素与 metadata `[官方]` <https://docs.unstructured.io/open-source/concepts/document-elements>，`hi_res` 用 `detectron2_onnx` 与 `auto` 对 PDF 落 `ocr_only` 见 `[官方]` <https://docs.unstructured.io/open-source/core-functionality/partitioning>
- Docling 论文 `[论文]` <https://arxiv.org/abs/2408.09869>（DocLayNet 版面 + TableFormer 表格，MIT），标题层级三信号 `[官方]` <https://docling-project.github.io/docling/usage/heading_levels/>，文档模型 `[官方]` <https://docling-project.github.io/docling/concepts/docling_document/>，`do_ocr` 默认值 `[开源]` <https://github.com/docling-project/docling/blob/main/docling/datamodel/pipeline_options.py>
- marker README（输出、`section_hierarchy`、`polygon`、`table_of_contents`、许可、各模式吞吐）`[开源]` <https://github.com/datalab-to/marker>，标题层级实现 `[开源]` <https://github.com/datalab-to/marker/blob/master/marker/processors/sectionheader.py>
- Azure Layout `[官方]` <https://learn.microsoft.com/en-us/azure/ai-services/document-intelligence/prebuilt/layout>，响应字段 `[官方]` <https://learn.microsoft.com/en-us/azure/ai-services/document-intelligence/concept-analyze-document-response>，配额 `[官方]` <https://learn.microsoft.com/en-us/azure/ai-services/document-intelligence/service-limits>
- Textract LAYOUT 响应 `[官方]` <https://docs.aws.amazon.com/textract/latest/dg/layoutresponse.html>，`Block` 字段 `[官方]` <https://docs.aws.amazon.com/textract/latest/APIReference/API_Block.html>，限额 `[官方]` <https://docs.aws.amazon.com/textract/latest/dg/limits-document.html>
- Google 处理器与页数 `[官方]` <https://cloud.google.com/document-ai/docs/processors-list>，Document 字段 `[官方]` <https://cloud.google.com/document-ai/docs/reference/rest/v1/Document>，Layout Parser 分块与上限 `[官方]` <https://cloud.google.com/document-ai/docs/layout-parse-chunk>
- Reducto 响应格式 `[官方]` <https://docs.reducto.ai/parse/response-format>，r-1 默认行为 `[官方]` <https://docs.reducto.ai/parse/r-1>，计费 `[官方]` <https://docs.reducto.ai/reference/credit-usage>
- Chunkr 输出 `[官方]` <https://docs.chunkr.ai/pages/features/parse/outputs>，限额 `[官方]` <https://docs.chunkr.ai/pages/task-system/limits>，许可 `[开源]` <https://github.com/lumina-ai-inc/chunkr>

---

## 3. 第三层：官方 RAG-over-PDF 指南推荐什么

| 指南 | 推荐的切分单位 | 页码怎么带 |
|---|---|---|
| LlamaIndex 框架 | Node 即块，示例 `SentenceSplitter(chunk_size=1024, chunk_overlap=20)`，按 token | 没有专门页码字段，靠 metadata 向下继承 `[官方]` <https://developers.llamaindex.ai/python/framework/module_guides/loading/node_parsers/> |
| Azure AI Search（Content Understanding 技能） | `fixedSize` 按字符；`semantic` 按版面、段落、标题边界加 token 长度 | chunk 的 `locationMetadata` 带 `pageNumberFrom` / `pageNumberTo` `[官方]` <https://learn.microsoft.com/en-us/azure/search/cognitive-search-skill-content-understanding> |
| Azure AI Search（Document Layout 技能） | `chunkingProperties.unit=characters`，按 markdown 小节加段落句界 | `locationMetadata` 给页码或章节 `[官方]` <https://learn.microsoft.com/en-us/azure/search/cognitive-search-skill-document-intelligence-layout> |
| AWS Bedrock Knowledge Base | fixed-size（token 加 overlap 百分比）、default（约 300 token，按句子边界）、hierarchical（父子）、semantic、不切 | 引用结果带 `x-amz-bedrock-kb-document-page-number`；官方明说不用 chunking 就没有页码 `[官方]` <https://docs.aws.amazon.com/bedrock/latest/userguide/kb-chunking-parsing.html> |
| Google Vertex AI RAG Engine | 摄取时切块，粒度由 `RagFileChunkingConfig` 控制，可挂 Document AI Layout Parser | `RagChunk.pageSpan{firstPage,lastPage}`，1 起 `[官方]` <https://cloud.google.com/vertex-ai/generative-ai/docs/reference/rest/v1/RagChunk> |

一句话读法：三家云厂商都把「页码」做成 chunk 的字段，不是句子级坐标。要句子级角标，得回到解析服务那一层的 bbox。

---

## 4. 逐家机制摘录（只写官方说清楚的）

**Claude（Anthropic）。** 官方把链路写清了。系统把 PDF 每一页转成图像，同时抽出该页文本，两者一起给模型 `[官方]` <https://platform.claude.com/docs/en/build-with-claude/pdf-support>。限制是整请求 128 MB，每次请求 600 页，上下文窗口不足 1M token 时降为 100 页。同一份文档还有一条实践说明：密集 PDF 会因为「每页都当图像处理」而先撞上下文上限，官方建议拆文件或降采样内嵌图片。引用机制另有一页：文本抽出后按句子切分，PDF 的引用带 1 起的页区间，官方同时写明「不能引用 PDF 里的图像」`[官方]` <https://platform.claude.com/docs/en/build-with-claude/citations>。这一页也回答了「切分单位」的问题，产品层是按句子切。

**LlamaParse。** `fast` 档不对页面跑任何模型，当前版本仍返回 markdown 与 items（只有 pin 在 2026-06-15 之前的老版本才退化成纯文本）。`cost_effective` 起才上模型，`agentic_plus` 默认开图表解析。每个 item 带 `type`、`md`、`bbox`，`bbox` 单位是页面点，原点左上，可带每框 `confidence`。表格能报 `parse_concerns`（例如 `inconsistent_row_cell_count`）。页码是页数组的 `page_number`，1 起，用于把 markdown、items、metadata、截图对到同一页。

**Unstructured。** 四种策略按「规则 vs 模型」分。`fast` 是规则抽取，官方说约比主流图像转文本模型快 100 倍，不推荐用于图像型文件。`hi_res` 用 `detectron2_onnx` 做版面，官方推荐给「对元素分类正确率敏感」的场景。`auto` 是默认值，官方说明在 PDF 上若允许推断表格则落 `hi_res`，否则落 `ocr_only`。元素有 `Title`，但没有层级数字，层级只能靠 `parent_id` 和 `by_title` 切块顺序推断。

**Docling。** 三信号按标题逐一判定优先级，不是整篇一刀切。第一位是 PDF 书签，官方说书签「就是作者自己声明的层级」，按标题文本加页码匹配，允许带或不带编号前缀。第二位是标题编号，识别 `PART`、`CHAPTER`、`SECTION`、`§` 等关键字，以及罗马数字、阿拉伯数字、`1.1` 这种点分数字、`(a)` 这种括号字母，默认排序 `part → chapter → division → subdivision → article → roman_u → arabic → alpha_u → alpha_l → roman_l`。第三位才是视觉样式，读字号、字重、倾斜、字母大小写。这个阶段默认关闭，理由是「错的层级比没有层级更糟」。

**marker。** 标题层级来自几何。`SectionHeaderProcessor` 收集所有 `SectionHeader` block 的行高，用 KMeans 聚成 `level_count` 个桶（默认 4），行高越大级别越高。走 VLM 抽出来的标题则保留模型给出的 `<h1>..<h6>`。README 的 metadata 还带一份 `table_of_contents`（`page_id` 加 `polygon`），标注为 computed，与 PDF 自带书签不是同一份数据。

**Azure、AWS、Google 的差异。** 三家都保页码和坐标，差别在标题语义。Azure 给 `title` 与 `sectionHeading` 两级语义再加 `sections[]` 父子结构。Google 只有 Layout Parser 给 `heading-1..5`，Document OCR 的输出里没有标题角色。AWS 只到 `LAYOUT_SECTION_HEADER` 一层，附带隐含阅读顺序（从左到右、上到下），没有 h1/h2 深度字段。

---

## 5. 一句话结论（表 3）

| 对象 | 一句话 |
|---|---|
| ChatGPT | 只公开容量，处理方式一格未公开 |
| Claude | 唯一公开到引用机制的：每页转图、抽文本、按句切分、引用给 1 起的页区间 |
| Gemini（Apps） | 只公开附件数与大小 |
| NotebookLM | 引用能跳到引句但不声明页码，来源过短时降级为整篇引用 |
| Perplexity | 只说长文件抽取最重要部分，其余未公开 |
| Kahoot | 只有第三方转述的 154 页上限，官方页未取到 |
| Quizlet / Wayground | 未公开 |
| LlamaParse | 页码、坐标、1–6 级标题都给，按页付钱，最贵一档每页 25 信用点（Fast 是 1 信用点、每千页 $1.50） |
| Unstructured | 标题只到 `Title`，没有层级数字，强在元素分类 |
| Docling | 层级要自己开，开了靠书签、编号、字号，跟 PyMuPDF 走同一条路 |
| marker | 层级由行高聚类而来，页码坐标表格一次给全 |
| Azure DI | 标题语义加 `sections` 父子最完整，页数上限 2,000 |
| AWS Textract | 页码坐标齐，标题只一层 |
| Google DocAI | 只有 Layout Parser 有 `heading-1..5` |
| Reducto | 块级 `original_page` 直接支持跳原文 |
| Chunkr | 内建 chunk 加 bbox，开源版 AGPL |
| 云厂商 RAG 指南 | 页码做成 chunk 字段，不做句子级坐标 |

---

## 6. 我的判断（不是事实）

1. **「PDF 有没有标题层级」和「PDF 有没有页码」是两个难度的问题。** 页码是二进制里的物理事实，任何解析器都能给。标题层级是语义，主流做法是三条文本信号加一个分类器，分类器只负责「这块像不像标题」。
2. **所以引入版面模型的收益不在层级。** 收益在读序（多栏）、表格结构、扫描件。这三样恰好是我们当前不需要的，与我们上一份报告的结论一致。
3. **跨页合并会把「输出页号」和「源页号」拆开，要用后者。** Reducto 明给两个字段，`page` 是输出页、`original_page` 是源文件页。LlamaParse 用 `merged_from_pages` 与 `merged_into_page` 表达同一件事。做「点角标跳原文」时，存源页号，否则合并过的表会跳到错页。
4. **「置信度」在工程上几乎没有用。** 四家都给，但没有一家公开阈值怎么定、低置信怎么处理。真要用，得自己拿样本标定，别指望默认值。
5. **Bedrock 那条「不用 chunking 才给页码」是产品妥协，不是技术限制。** 切块后页码变成一段区间，单个整数装不下。Azure 与 Google 用区间（`pageNumberFrom/To`、`pageSpan`）解决，AWS 选择不切。

---

## 7. 只有 PyMuPDF + 一个可选重依赖，最优解是什么

先说结论：**零额外依赖这一档就能拿到页码、坐标、标题层级三样，而这三样正是做「点角标跳原文」的最小集合。** 业界花重依赖买的是版面读序、表格结构、扫描件，不是这三样。

### 档位 1：零额外依赖（PyMuPDF 单干）

拿得到：

- 页码。`page.number` 天生就有。
- 标题层级。按 Docling 公布的同一套优先级做：先 `get_toc()` 书签，再标题文本的编号前缀（`3.1`、`第三章`、`(a)`），最后字号聚类。三条信号的排序有官方文档背书，不是我们拍脑袋。
- 坐标。`page.get_text("dict")` 给每个 span 的 `bbox`，原点左上，与 LlamaParse 的约定一致。
- 结构树。tagged PDF 的 `TEXT_COLLECT_STRUCTURE` 能给 `H1..H6` 角色，上一份报告实测 27 个上传件里 20 个可用。

拿不到：

- 「这块是标题」的判定靠启发式。零依赖时用结构树、字号、行长短、编号前缀来判断；Docling 与 marker 用版面模型做这一步。级数由三信号给，判定要不要模型是两件事。
- 扫描件。本机实测 `pymupdf 1.28.2` 只有显式的 `page.get_textpage_ocr`，没有官方 latest 文档（2.x）描述的那套自动 OCR。`Document.to_chunks` 同样不存在，`TEXT_COLLECT_STRUCTURE=256` 倒是有的。
- 多栏课件的正确读序。没有版面模型，双栏会被按行拼错。
- 表格结构。只能拿到文本流。
- 版面级置信度。

代价：约 150 行解析代码加一次聚类，无新依赖。这正是上一份报告建议的落点。

### 档位 2：加一个轻依赖（OCR 引擎）

依赖是什么：RapidOCR（ONNX 系，CPU 可跑）或 Tesseract。PyMuPDF 的 `get_textpage_ocr` 直接调它，不需要换解析框架。官方给出两个引擎在同一语料上的准确率，RapidOCR 85.20%、Tesseract 78.31%（ExtractBench，370 份文档，官方推荐 RapidOCR）`[官方]` <https://pymupdf.readthedocs.io/en/latest/ocr/index.html>。

多拿到：扫描件的文本，以及扫描件上的行级框。混合语料里那部分原本抽出空文本的 PDF 能进检索。

仍然拿不到：版面读序、表格结构、版面置信度。

代价：一个安装项，加单页 OCR 的时间成本。触发要自己写，按页判断「文本长度接近 0 且图片覆盖率高」再调 `get_textpage_ocr`。升级到 PyMuPDF 2.x 后这层胶水才有机会省掉。

### 档位 3：加一个重依赖（版面模型）

两个现实选项。Docling（MIT，DocLayNet 版面加 TableFormer 表格，`do_ocr` 默认开）或 marker（Apache-2.0 代码，权重 OpenRAIL-M，README 自报 `balanced` 16.9 页每秒、`vllm` 4.5 页每秒）。

多拿到：多栏读序、表格结构、扫描件上的版面，以及不需要自己写字号聚类的标题识别。Docling 还能额外把层级按书签、编号、样式补回来（要显式开）。

仍然拿不到：页码这件事不会变好，页码本来就有。层级也不会比档位 1 更准，因为 Docling 补层级用的就是我们档位 1 的那三条信号。

代价：PyTorch 及其模型权重、每份文档秒级到数十秒的 CPU 时间、Windows 下的安装摩擦。对「一份课件出几道题」这种负载，这笔账不划算。

### 一句话

页码和坐标不需要买，标题层级买不到，版面与表格才需要买。我们当前的缺口是零。

---

## 8. 还没查清

| 缺口 | 影响 | 怎么补 |
|---|---|---|
| Quizlet、Kahoot、Wayground 的 PDF 限制与机制 | 表 1 这三格只能写未公开，Kahoot 只有第三方转述 | 三家的帮助中心都在 Cloudflare 后面（403 / 202），要带浏览器会话或登录后再抓 |
| Gemini 与 NotebookLM 的页数上限 | 表 1 写未公开 | 官方把页数写进 JS 渲染的表格，需渲染后再读，或问销售 |
| LlamaParse 在中文课件上的 `heading.level` 准确率 | 决定「按页付钱」值不值 | 拿我们的 57 页课件跑一次对比书签 |
| PyMuPDF 1.28.2 在中文扫描件上的 OCR 质量 | 决定档位 2 值不值 | 本机装 RapidOCR，用一份扫描件实测字数与错字 |
| 各家 `confidence` 的标定方式 | 决定能不能当质量门用 | 无官方文档，只能自测 |
