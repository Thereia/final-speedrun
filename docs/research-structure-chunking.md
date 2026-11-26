# 结构感知切分与 PDF 结构来源 · 调研

> 状态：**一手来源调研**，2026-11-27。用于回答两件事：业界怎么把"切块对齐文档结构"落地，以及在我们这套 Python 栈（PyMuPDF + python-docx + pgvector）里 PDF/DOCX 的结构到底能从哪来。
> 方法：只采信官方文档、官方仓库源码、论文原文，以及**在本机对真实文件实测**。每条结论后给链接并标 `[官方]` / `[开源]` / `[论文]` / `[第三方]`。实测结论单独标 `[实测]` 并写清测量条件。查不到的写「未公开 / 未验证」。所有推测集中在 §11，不与事实混写。
> 实测环境：`pymupdf 1.28.2`、`python-docx 1.2.0`、Python 3.13.11（本机 `E:\develop\python`）。样本为 `Chapter 03--词法分析.pdf`（57 页课件）、`backend/uploads` 下 27 个真实上传 PDF、6 个 DOCX。测试脚本只读，不写文件。

---

## 0. 结论速览

| 问题 | 结论 | 证据强度 |
|---|---|---|
| 主流库怎么切 | 分两派：纯文本递归（LangChain）、按元素/标题切（Unstructured `by_title`、PyMuPDF `to_chunks`）；LlamaIndex 走 token 级句子切分 + 多级父子节点 | 高（读源码） |
| 块要不要带父标题 | 要，且「把上下文写进被 embedding 的文本」有实测增益：Anthropic 报检索失败率 5.7%→3.7% | 高（官方实测） |
| 中文差异 | LangChain 无中文语言预设；LlamaIndex 的备用句子正则已含 `，。？！`；SemanticChunker 默认只认 `.?!` | 高（读源码） |
| 块大小 | 检索取 200–400 token 的启发式切分在公开评测里最稳；800/400（OpenAI 默认）在同类评测里几乎垫底 | 中（单一技术报告） |
| 结构优先还要不要 overlap | 不需要跨边界 overlap，且 overlap 会拉低 IoU；库层面默认就只对「超长元素被硬切」时加 overlap | 高（源码默认值 + 评测） |
| PDF 书签覆盖面 | 差。27 个上传 PDF 里只有 10 个有 TOC | 实测 |
| PDF 结构树覆盖面 | 比书签好得多。27 个里 20 个是 tagged PDF，含抽样确认的 2 个无书签但结构树里有 `H1` | 实测 |
| 字号推断标题 | 单页取最大字号在本课件上 57/57 复现书签标题；但全局固定阈值会误判（24pt 与 28pt 混用） | 实测（n=1 课件） |
| 扫描件 / OCR | PyMuPDF 自带自动 OCR（RapidOCR/Tesseract），官方给出的准确率 85.20% / 78.31%，OCR 比文本抽取慢约 1000 倍 | 高（官方） |
| DOCX 标题 | 内置样式在文件里存英文名，`python-docx` 只能按英文名取；中文"标题 1"是否出现**未验证**；`w:outlineLvl` 是语言无关的可靠依据 | 高（官方文档 + 实测） |
| 值不值得引入 layout 模型 | 不值。我们只需要标题层级，结构树 + 字号两档已经够；引入 torch 系模型代价大、中文效果无本机数据 | 中 |

---

## 1. 结构感知切分在工程上怎么做（A 部分）

### 1.1 六个主流实现的默认行为对照

| 库 / 组件 | 切分单位 | 层级处理 | 块携带父标题？ | 关键默认值 |
|---|---|---|---|---|
| LangChain `RecursiveCharacterTextSplitter` | 字符 | 无。靠 separator 列表逐级降级，不认识标题 | 否 | `chunk_size=4000`、`chunk_overlap=200`、`separators=["\n\n","\n"," ",""]`、`keep_separator=True`（Recursive 覆写） |
| LangChain `MarkdownHeaderTextSplitter` | 行（按 `#` 判定） | 有。维护 `header_stack`，按级别弹出 | **是**。metadata 写 `Header 1/2/3`，且默认把标题行从正文删掉 | `strip_headers=True`、`return_each_line=False` |
| Unstructured `chunk_by_title` | document element（partition 产物） | 有。Title 元素即边界 | 否（标题是独立 element，随 section 一起进 chunk） | `max_characters=500`、`combine_text_under_n_chars=max_characters`、`multipage_sections=True`、`overlap=0`、`overlap_all=False` |
| LlamaIndex `SentenceSplitter` | token | 无结构，只有段落/句子优先 | 只影响预算（见 1.3） | `chunk_size=1024` token、`chunk_overlap=200`、`paragraph_separator="\n\n\n"` |
| LlamaIndex `HierarchicalNodeParser` | token，多级 | 有。默认 `chunk_sizes=[2048,512,128]`，建 PARENT/CHILD 关系 | 通过父子关系间接实现 | 每级都是 `SentenceSplitter`，`chunk_overlap=20` |
| LangChain `SemanticChunker` | 句子 | 无 | 否 | 相邻句向量距离，`breakpoint_threshold_type="percentile"`、阈值 95、`sentence_split_regex=r"(?<=[.?!])\s+"` |

来源：

- LangChain 递归分离器源码 `[开源]` <https://github.com/langchain-ai/langchain/blob/master/libs/text-splitters/langchain_text_splitters/character.py>，基类默认值 `[开源]` <https://github.com/langchain-ai/langchain/blob/master/libs/text-splitters/langchain_text_splitters/base.py>
- Markdown 分离器源码 `[开源]` <https://github.com/langchain-ai/langchain/blob/master/libs/text-splitters/langchain_text_splitters/markdown.py>
- SemanticChunker 源码 `[开源]` <https://github.com/langchain-ai/langchain-experimental/blob/main/libs/experimental/langchain_experimental/text_splitter.py>
- Unstructured 分块文档 `[官方]` <https://docs.unstructured.io/open-source/core-functionality/chunking>，`by_title` 源码 `[开源]` <https://github.com/Unstructured-IO/unstructured/blob/main/unstructured/chunking/title.py>
- LlamaIndex `SentenceSplitter` 源码 `[开源]` <https://github.com/run-llama/llama_index/blob/main/llama-index-core/llama_index/core/node_parser/text/sentence.py>，常量 `[开源]` <https://github.com/run-llama/llama_index/blob/main/llama-index-core/llama_index/core/constants.py>，`HierarchicalNodeParser` 源码 `[开源]` <https://github.com/run-llama/llama_index/blob/main/llama-index-core/llama_index/core/node_parser/relational/hierarchical.py>

几个容易被说错、以源码为准的细节：

1. `RecursiveCharacterTextSplitter` 的默认分隔符是 `["\n\n","\n"," ",""]`，注释里说"逐个尝试直到能切"，最后 `""` 表示退化到逐字符。它的"递归"是**字符序列的降级**，不是文档层级。
2. `MarkdownHeaderTextSplitter` 聚合块的规则是"metadata 完全相同才合并"。同一标题下的行合并成一个块，标题行本身被丢弃（`strip_headers=True`），标题只活在 metadata 里。
3. Unstructured 明确反对给正常块加 overlap，文档原话是 `overlap_all` 会带来 "a certain level of 'pollution' of otherwise clean semantic chunk boundaries"。它的 `overlap` 默认 0，只在「单个元素超长被硬切」时才生效。
4. LlamaIndex 的 `chunk_size` 单位是 **token**（默认 tokenizer 来自 `get_tokenizer()`），LangChain 基类的 `length_function` 默认是 `len`，即**字符**。跨库抄参数必须先换算。
5. PyMuPDF 2.x 也有自己的分块器 `Document.to_chunks()`，见 §6.4。它的默认值是 `max_tokens=400`、`min_tokens=120`、`respect_section_starts=True`，边界来自布局检测到的标题框而不是 PDF 书签。

### 1.2 breadcrumb（携带父标题路径）有没有实测证据

有，但证据的形态是「把文档级上下文拼到块前面再 embed」，不是「metadata 里放个字段」。

| 做法 | 报告的效果 | 来源 |
|---|---|---|
| Contextual Embeddings（每块前拼 50–100 token 的块专属上下文，Claude 生成） | top-20 检索失败率 5.7%→3.7%，降 35% | Anthropic `[官方]` <https://www.anthropic.com/news/contextual-retrieval> |
| Contextual Embeddings + Contextual BM25 | 5.7%→2.9%，降 49% | 同上 |
| 再叠加 rerank | 5.7%→1.9%，降 67% | 同上 |
| 只拼"文档摘要"这种粗粒度上下文 | Anthropic 明说 "we experimented and saw very limited gains" | 同上 |
| LlamaIndex 的 metadata 感知切分 | 不是效果证据，是工程约束：metadata 的 token 从 `chunk_size` 里扣，`effective_chunk_size = chunk_size - len(tokenizer(metadata_str))`，metadata 过长直接报错或警告 | `[开源]` sentence.py 的 `split_text_metadata_aware` |

这张表说明两件事。第一，"带上下文"确实有增益，而且增益来自**块专属**的具体上下文（章节名、本文档讲什么），不是文档摘要。第二，上下文写进被 embed 的文本才有这个增益；只放在 metadata 字段里、检索时不参与向量化，Anthropic 的实验没有覆盖，属于未验证。

PyMuPDF 2.x 的做法可以作为旁证：它的 `chunk.tagged_content` 就是"chunk 文本 + section 标题 + 页码 + 内容类型"，官方 cookbook 直接建议把 `tagged_content` 送去 embedding，`chunk.text` 用来展示。`[官方]` <https://pymupdf.readthedocs.io/en/latest/chunking/index.html>

### 1.3 递归切分的实际分层与中文差异

各库的优先级顺序（从高到低）：

| 库 | 顺序 |
|---|---|
| LangChain 递归 | 段落 `\n\n` → 换行 `\n` → 空格 → 单字符 |
| LangChain Markdown 预设 | `\n#{1,6} ` → 代码块围栏 → 水平线 → 段落 → 换行 → 空格 → 单字符 |
| LlamaIndex `SentenceSplitter` | 段落分隔 `\n\n\n` → 句子 tokenizer（默认 nltk）→ 备用句子正则 `[^,.;。？！]+[,.;。？！]?` → 空格 → 单字符 |
| Unstructured | element 边界（Title / 页边界）→ 元素内部超长才退化到 text-splitting |
| 我们现在的 `BaseParser._split_text` | `\n\n` → `\n` → 硬切（且段落边界早于 `MIN_CHUNK_SIZE=300` 时宁可硬切） |

中文与英文的三处实质差别，都能在源码里看到：

1. **LangChain 没有中文语言预设**。`Language` 枚举里没有 zh 成员，`from_language` 只能选到 markdown/latex/html 这些。`[开源]` character.py 的 `Language` 类定义。
2. **LlamaIndex 把中文标点写进了备用正则**：`CHUNKING_REGEX = "[^,.;。？！]+[,.;。？！]?|[,.;。？！]"`。这是库里唯一一处显式的 CJK 适配。
3. **SemanticChunker 的默认句子正则只认 `.?!`**，`r"(?<=[.?!])\s+"` 依赖句号后跟空白，而中文句号后通常没有空格、整段没有空格，直接用会把整页当一个"句子"。要用于中文必须换正则，同时把 `breakpoint_threshold_type` 从默认 `percentile` 重新标定，因为断点阈值是相对分位数，语料换了分布就变了。

另外 `SemanticChunker` 的成本问题有论文结论：三项检索相关任务上，"语义切分的计算开销没有得到一致性能增益的补偿"。`[论文]` <https://arxiv.org/abs/2410.13070>

### 1.4 块大小与重叠的常见取值

| 来源 | 取值 | 说明 |
|---|---|---|
| LangChain 基类 | 4000 字符 / 200 字符 | 库默认值，不是推荐值 |
| OpenAI Assistants file search 默认 | 800 token / 400 token overlap | 被 Chroma 评测点名"recall 略低于平均，其余指标最低" |
| Anthropic contextual retrieval 成本估算 | 800 token 块、8k token 文档 | 只是成本模型的假设 |
| Chroma 技术报告最优区间 | 200–400 token，overlap 0 | `RecursiveCharacterTextSplitter` 200/0：recall 88.1、precision 7.0、IoU 6.9；800/400：recall 85.4、precision 1.5、IoU 1.5 |
| Unstructured | `max_characters=500`（字符） | 硬上限，默认 `overlap=0` |
| LlamaIndex | 1024 token / 200 token | 句子优先 |
| PyMuPDF 2.x `to_chunks` | `max_tokens=400`、`min_tokens=120` | 400 是对齐 embedding 输入的起点 |
| 我们现在的实现 | 800 字符 / 100 字符 overlap | `backend/parsers/base.py` |

Chroma 报告的完整数字 `[第三方/技术报告]` <https://www.trychroma.com/research/evaluating-chunking>：

| 策略 | 大小 | overlap | recall | precision | IoU |
|---|---|---|---|---|---|
| Recursive | 800（均值 661） | 400 | 85.4 | 1.5 | 1.5 |
| Recursive | 400（均值 312） | 200 | 88.1 | 3.3 | 3.3 |
| Recursive | 400（均值 276） | 0 | 89.5 | 3.6 | 3.6 |
| Recursive | 200（均值 137） | 0 | 88.1 | 7.0 | 6.9 |
| ClusterSemantic | 400（均值 182） | 0 | 91.3 | 4.5 | 4.5 |

关于"结构优先了还要不要 overlap"，库里已经有现成答案，而且是默认行为：Unstructured 的 `overlap` 只在硬切超长元素时才生效、`overlap_all` 默认关闭；PyMuPDF 2.x 用 `respect_section_starts=True` 保证新章节的起始块不会被合并进上一节，并且把"小节太短"交给 `min_tokens` 合并而不是靠 overlap 补上下文。Chroma 的 IoU 指标本身惩罚冗余，所有 overlap>0 的组合 IoU 都更低。

---

## 2. PDF 书签 / 大纲（B1）

### 2.1 API 事实

`Document.get_toc(simple=True)` 返回 `[level, title, page]`，`simple=False` 每行多一个目标详情 dict（`kind/xref/page/to/zoom`），实测 1.28.2：

```python
[1, 'Slide 5: 3.1 词法分析程序与语法分析程序的关系', 5,
 {'kind': 1, 'xref': 207, 'page': 4, 'to': Point(0.0, 0.0), 'zoom': 0.0}]
```

`level` 从 1 开始，表示书签嵌套深度。文档层面的对象 `Document.outline` 提供 `down/next/page/title/dest` 等指针，可以手动遍历整棵树。`[官方]` <https://pymupdf.readthedocs.io/en/latest/outline.html>

### 2.2 什么样的 PDF 有、什么样的没有（实测）

对 `backend/uploads` 下 27 个真实上传 PDF 全量扫码：

| 指标 | 数量 |
|---|---|
| 总数 | 27 |
| 有 `StructTreeRoot` 且 `MarkInfo <</Marked true>>`（tagged PDF） | 20 |
| 有 TOC（`len(get_toc())>0`） | 10 |
| 既 tagged 又有 TOC | 9 |
| tagged 但无 TOC | 11 |
| 既非 tagged 也无 TOC | 6 |

结论：**书签覆盖面差，只有不到四成；结构树覆盖面好得多。** 而且"tagged 但无书签"的文件里确实能从结构树里读出标题（见 §3.3 的实测）。

### 2.3 书签标题质量与 level 可靠性

实测 `Chapter 03--词法分析.pdf`（57 页，57 条书签）：

- 标题形如 `Slide N: <章节标题>`，`N` 与页码一致，前缀是导出工具加的幻灯片编号，不是内容。
- **全部 57 条的 level 都是 1**，书名层级信息为零。想要"章 → 节"两级结构，书签给不出来。
- 标题文本与页面文本的比对：取冒号后前 8 字比对，57/57 命中；取前 12 字比对，只有 53/57 命中（长标题在页面上换行或被截断）。这说明书签标题基本可信，但不能拿来当页内文本的精确锚点。

`level` 是否可靠，取决于生成 PDF 的工具。本轮没有找到官方对"level 语义保证"的说明，属于**未验证**；能确认的只有本课件这一类的实际形态（全 1 级）。

---

## 3. Tagged PDF / 结构树（B3，最重要的可行路径）

### 3.1 能不能读到

能，两条路。

**低层：直接走 xref。** 1.28.2 实测：

```python
catalog = doc.pdf_catalog()                      # 1
doc.xref_get_key(catalog, "StructTreeRoot")      # ('xref', '260 0 R')
doc.xref_get_key(catalog, "MarkInfo")            # ('dict', '<</Marked true>>')
doc.markinfo                                     # {'Marked': True, 'UserProperties': False, 'Suspects': False}
root = 260
doc.xref_get_keys(root)                          # ['Type','RoleMap','ParentTree','K','ParentTreeNextKey']
```

结构元素（`/StructElem`）的键是 `P`（父）、`S`（角色名，如 `/H2`）、`K`（子，可能是整数 MCID 或引用数组）、`Pg`（所在页）。页对象上有 `StructParents` 整数，用来把 MCID 映射回内容流。

**高层：一次调用拿到带角色名的嵌套树。** `page.get_text("dict", flags=<默认位>|TEXT_COLLECT_STRUCTURE)` 的返回形状会完全改变：块变成 `{type, number, bbox, index, raw, std, blocks}`，`type==2` 是结构块，`std` 是标准角色名（`Document`/`Sect`/`H2`/`L`/`LI`/`LBody`/`Span`），`raw` 是原始角色名（如 `Textbox`），`type==0` 是文本叶子，里面有 `lines/spans`。`TEXT_COLLECT_STRUCTURE = 256`（`FZ_STEXT_COLLECT_STRUCTURE`）。

实测输出（第 5 页，缩进表示嵌套）：

```
type 2 std=Document  raw=Document
  type 2 std=Sect     raw=Sect
    type 2 std=Sect    raw=Textbox
      type 2 std=H2     raw=H2
        type 2 std=Span   raw=Span
          type 0           "3.1 "
        type 2 std=Span   raw=Span
          type 0           "词法分析程序与语法分析程序的关系"
    type 2 std=Sect    raw=Textbox
      type 2 std=L       raw=L
        type 2 std=LI      raw=LI
          type 2 std=Lbl     raw=Lbl → "◼"
          type 2 std=LBody   raw=LBody → "三种关系"
```

注意：本轮检索**没有在官方文档中找到 `TEXT_COLLECT_STRUCTURE` 的成文说明**（readthedocs 的 Text/OCR/Chunking 页面都没写它），上面这段是 1.28.2 的实测行为。用之前建议先在我们的样本上跑一遍回归，别把它当稳定契约。

### 3.2 真实中文课件的 tag 覆盖率（实测）

20/27 是 tagged，且都带 `MarkInfo <</Marked true>>`。`Chapter 03--词法分析.pdf` 的角色直方图（遍历 3254 个结构节点）：

| 角色 | 数量 | 角色 | 数量 |
|---|---|---|---|
| `/Span` | 1617 | `/L` | 113 |
| `/P` | 383 | `/Sect` | 57 |
| `/LI` | 227 | `/H2` | 56 |
| `/Lbl` | 227 | `/Link` | 4 |
| `/LBody` | 227 | `/Document` | 1 |
| `/Textbox` | 218 | `/H1` | 1 |
| `/Figure` | 119 | | |

`/Sect` 57 个正好一页一个，`/H2` 56 个 + `/H1` 1 个 = 57，与 57 条书签一一对应。也就是说这份课件的**每页标题都被标成了标题角色**。

### 3.3 tagged 不等于有标题（反向实测）

三个 tagged 但无书签的文件，用 `TEXT_COLLECT_STRUCTURE` 取标题角色：

| 文件 | 页数 | 前 3 页标题角色 | 抽到的标题 |
|---|---|---|---|
| `3c8c6414…pdf` | 67 | `/H1` ×3 | `Chapter 7: Deadlocks`、`The Deadlock Problem`、`The Deadlock Problem` |
| `648472cd…pdf` | 91 | `/H1` ×2 | `课程目标`、`具体目标 Operating System` |
| `691a521c…pdf` | 42 | 无 `H1..H6`、无 `Title` | 只有 `/P`、`/Sect`、`/Part`、`/L` |

所以结构树是有用的，但**第三档兜底仍然需要**（字号或"无标题"降级）。第三种情况（tagged 但正文全标 `/P`）是真实存在的。

### 3.4 一个版本陷阱

PyMuPDF 官方文档（readthedocs `latest`，标注覆盖到 2.2）里的 `Document.to_chunks()` 提供 `section_path`、`section_id`、`types`、`tagged_content`、`sections` 层级和 `diagnostics`，看起来正是我们要的东西。**但实测 1.28.2 没有这两个方法**：

```python
hasattr(doc, "to_chunks")   # False
hasattr(doc, "to_markdown") # False
```

`pip index versions pymupdf` 显示 1.28.2 与 2.x 是两个线（`LATEST: 2.2`），本项目 `backend/requirements.txt` 写的是 `PyMuPDF>=1.24.0`。所以 §6.4 把它列为"可选升级"，不是"现在就能用"。

官方还明确写了它的 section 来源：`The PDF TOC is never consulted, so a document without bookmarks still gets a fully populated section_path`。这句对我们的启发比 API 本身更重要：**结构从布局/结构树来，书签最多当旁证。**

---

## 4. 字号 / 字体推断标题（B2）

### 4.1 span 里有什么

`page.get_text("dict")` 的 span 键（1.28.2 实测）：`alpha, ascender, bbox, bidi, char_flags, color, descender, flags, font, origin, size, text`。line 键：`bbox, dir, spans, wmode`。block 键：`bbox, flags, lines, number, type`。

`flags` 的位含义来自 PyMuPDF 常量表 `[官方]`（`pymupdf/__init__.py`，readthedocs Constants 页）：

| 常量 | 值 | 含义 |
|---|---|---|
| `TEXT_FONT_SUPERSCRIPT` | 1 | 上标 |
| `TEXT_FONT_ITALIC` | 2 | 斜体 |
| `TEXT_FONT_SERIFED` | 4 | 衬线 |
| `TEXT_FONT_MONOSPACED` | 8 | 等宽 |
| `TEXT_FONT_BOLD` | 16 | 粗体 |

粗体判定就是 `span["flags"] & 16`。实测第 5 页：正文 `KaiTi 24pt flags=4`，标题 `SimHei 36pt flags=4`（**黑体不算 bold**），页眉 `TimesNewRomanPS-BoldMT 20 flags=20`（16+4）。所以"用 bold 判标题"在中文字体上会漏，字体名里带 `Hei`/`黑` 不代表 `flags` 有 bold 位。

### 4.2 阈值怎么定才稳（实测）

`Chapter 03--词法分析.pdf` 全文按"行的最大字号"统计字符量：

| 字号 | 字符数 |
|---|---|
| 24 | 6179 |
| 28 | 2412 |
| 20 | 1564 |
| 16 | 975 |
| 36 | 516 |
| 18 | 492 |

24pt 是正文，36pt 是页标题，但 28pt 有 2412 字，属于"另一种正文/小标题"。**任何全局固定阈值（比如"≥28pt 是标题"）都会把大量正文误判成标题。**

换一种做法，即"每页取最大字号的行当标题"，在这份课件上与书签标题对比：**57/57 命中**。原因是 slide 每页恰好一个标题，且标题字号严格大于正文。

两种做法都只在 n=1 课件上测过。稳妥的组合是：

1. 页内最大字号 + 与页内第二档字号的最小差值（差 < 2pt 视为不可分辨）；
2. 或文档级分位数（如 ≥ 95 分位）；
3. 任何情况下都不跨页复用绝对 pt 值。

### 4.3 多栏排版会怎么翻车

本轮没有多栏中文课件样本，**未验证**。能确认的相关事实只有两条：`get_text("dict")` 的 block 顺序是 MuPDF 的阅读顺序推断结果，不是逻辑顺序；`page.get_text("xhtml")` 按字号启发式直接吐 `<h1>`，实测这份课件的正文条目也被标成 `<h1>`（输出片段里 `◼三种关系:` 是 `<h1>`），说明库自带的字号启发式不能当标题权威。

---

## 5. 扫描件 / OCR（B5）

### 5.1 怎么判断是扫描件

PyMuPDF 官方 OCR 页给出的判据（不是阈值，是三个特征）`[官方]` <https://pymupdf.readthedocs.io/en/latest/ocr/index.html>：

- 页面几乎被一张图覆盖；
- 页面没有文本；
- 页面上有成千上万个小矢量图形（模拟文字的图形，不是文字）。

官方没有给数值阈值。我们的实测数据可以当参考基线：本课件 57 页文本长度 min 8 / 中位 197 / max 1022 字符，9 页含图片（最多 2 张）。也就是说"文本长度 > 0 但很小"是很常见的（8 字符的页），单靠长度阈值会误判，需要叠加"图片覆盖比例"。

### 5.2 本地 OCR 可行性

PyMuPDF 1.28 的自动 OCR 触发条件（官方原文的四条"decision tree"）：

1. PyMuPDF Layout 模块被导入（默认 True）；
2. `use_ocr=True`（默认）；
3. 系统装了 Tesseract；
4. 环境里有 `opencv-python`。

两条 OCR 路径的事实对比：

| 路径 | 前提 | 官方给的准确率 | 备注 |
|---|---|---|---|
| `page.get_textpage_ocr(...)` | 需 Tesseract + tessdata 语言包 | 78.31% | 老接口，OCR 结果存进 `TextPage` 复用 |
| 自动 OCR / RapidOCR adaptor | RapidOCR + ONNX Runtime（CPU） | **85.20%** | 首次使用会下载模型；官方推荐 |

两者都标 `[官方]`，来源同上。另外两条硬事实：OCR "比标准文本抽取慢约 1000 倍"（官方原话 about one thousand times slower）；OCR 出来的文本全部是 Tesseract 的 `GlyphLessFont` 隐藏文字，没有粗体、斜体、原始字体信息，也就是说**OCR 之后字号/字体推断标题这条路直接失效**。

本机 `python -m pip list` 里没有 tesseract、没有 rapidocr、没有 opencv，也没有 `pymupdf-layout`。要做 OCR 必须新增系统依赖。

---

## 6. Layout 分析模型（B4）

### 6.1 四个候选的事实对照

| 方案 | 许可 | 依赖体量 | CPU 可行性 | 中文课件效果 | 结论 |
|---|---|---|---|---|---|
| Docling | 代码 MIT（模型各自许可） | 需 torch；首跑下载约 0.5GB 模型 | 官方支持 macOS/Linux/Windows x86_64；第三方实测 CPU 约 9–10 秒/复杂 PDF | 未验证 | 能力远超我们所需 |
| marker | 仓库 LICENSE 现为 Apache-2.0 | 需 torch + 模型权重 | 未在本机验证 | 未验证 | 同上 |
| Unstructured `hi_res` | Apache-2.0（模型另有许可） | Detectron2/YOLOX，首次约 500MB 模型下载，还需 poppler | 官方定位是"慢但更准"，无 GPU 有 OOM 报告（第三方） | 未验证 | 同上 |
| `pymupdf-layout` | **AGPL-3.0 或 Artifex 商业授权**（与 PyMuPDF 同款双授权） | 无 torch，GNN 直接在 PDF 内部数据上跑 | 官方称 CPU-only、比视觉模型快 10 倍 | 未验证 | 与现有栈同源，最省事 |

来源：

- Docling 仓库与许可 `[开源]` <https://github.com/docling-project/docling>（README 明写 "The Docling codebase is under MIT license"），技术报告 `[论文]` <https://arxiv.org/abs/2408.09869>
- Docling CPU 表现与 torch 体积 `[第三方]` <https://docling.org/install/>
- marker 许可文件 `[开源]` <https://github.com/datalab-to/marker/blob/master/LICENSE>（正文是 Apache License 2.0）。网上仍有"GPL-3.0/研究许可、商用需 Datalab 授权"的说法 `[第三方]`，与仓库当前 LICENSE 冲突，**以仓库文件为准但需按 tag 复核**
- Unstructured 分区策略 `[官方]` <https://docs.unstructured.io/open-source/concepts/partitioning-strategies>；hi_res 用 Detectron2 与模型体积 `[第三方]` <https://theneuralbase.com/unstructured/learn/intermediate/hi-res-uses-detectron2-models/>
- `pymupdf-layout` 版本与双授权 `[官方]` <https://pypi.org/project/pymupdf-layout/>

### 6.2 我们要不要引入

不建议。理由不是"模型不好"，而是**我们只要标题层级**，而标题层级在 §3 的结构树里已经是结构化数据（有 `H1/H2` 角色），在 §4 的字号里也已经能 57/57 复现。引入 torch 系模型换来的是版面、表格、阅读顺序，这些我们现在不用；代价是几百 MB 依赖、CPU 上每份文档数秒到数十秒、Windows 上的安装摩擦，以及中文课件效果完全没有本机数据。

---

## 7. DOCX 结构（B6）

### 7.1 python-docx 能拿到什么

官方文档明确的一条，直接决定我们怎么写判断逻辑：

> Built-in styles are stored in a WordprocessingML file using their English name, e.g. 'Heading 1', even though users working on a localized version of Word will see native language names in the UI, e.g. 'Kop 1'. Because python-docx operates on the WordprocessingML file, style lookups must use the English name.

`[官方]` <https://python-docx.readthedocs.io/en/latest/user/styles-using.html>

也就是说：**本地化 Word 存盘时，内置标题样式的 `w:name` 仍然是英文**，`paragraph.style.name` 拿到的是 `"Heading 1"`，不是"标题 1"。中文界面上显示的"标题 1"只是 UI 翻译。

### 7.2 实测（python-docx 1.2.0）

`ParagraphStyle` 暴露 `name`、`style_id`、`base_style`、`builtin`、`paragraph_format`、`font`、`next_paragraph_style`。`ParagraphFormat` 的属性列表里**没有** `outline_level`：

```
['alignment','element','first_line_indent','keep_together','keep_with_next',
 'left_indent','line_spacing','line_spacing_rule','page_break_before','part',
 'right_indent','space_after','space_before','tab_stops','widow_control']
```

大纲级别只能读 XML。实测 6 个 DOCX（都是项目 fixture，同一份"操作系统 第 3 章"）：

| 样式名 | styleId | 样式定义里的 `w:outlineLvl` | builtin |
|---|---|---|---|
| Heading 1 | `Heading1` | 0 | True |
| Heading 2 | `Heading2` | 1 | True |
| Heading 3 | `Heading3` | 2 | True |
| … | … | … | … |
| TOC Heading | `TOCHeading` | 9 | True |

段落本身没有 `w:outlineLvl`（继承样式），`paragraph.style.base_style.name == "Normal"`。所以判定标题最稳的一条是**读样式定义里的 `w:outlineLvl`**，它和语言、样式名、界面翻译全都无关；`style_id` 的 `Heading\d`、`name` 的 `Heading N` 只能当次要信号。

### 7.3 中文"标题 1"这个坑

本轮**没有拿到真实的 WPS/中文 Word 导出的 DOCX**（`backend/uploads` 里 6 个 docx 都是项目自己生成的 fixture，样式名全是英文）。所以"WPS 会不会把 `w:name` 写成 `标题 1`、styleId 写成 `1`"属于**未验证**。

防御性写法（推断，见 §11）：判定顺序用 `w:outlineLvl`（样式或段落任一存在）→ `style_id` 匹配 `^Heading\d$` → `style.name` 匹配 `^Heading [1-9]$|^标题 ?[1-9]$`；三者皆无则按"正文"处理，不猜。

### 7.4 表格与图片

`Document.tables` 与 `Document.inline_shapes` 都能枚举，但这不代表正文顺序。python-docx 的 `doc.paragraphs` **不包含**表格里的段落，也不含文本框内容；表格在图元流里的位置要用 `paragraph.iter_inner_content()` 或直接遍历 `w:body` 子元素。我们的课件场景里表格少，本轮 6 个 DOCX 的 `tables` 与 `inline_shapes` 都是 0，**多表格/图文混排未验证**。

---

## 8. 与我们场景直接相关的判断（C 部分）

### 8.1 用"书签/标题"当知识点粒度，合并规则怎么定

能抄的现成规则只有三条，都有源码/文档依据：

| 规则 | 出处 | 说明 |
|---|---|---|
| 标题是硬边界 | Unstructured `is_title` 谓词 | 遇到 Title 元素一定开新块，不跨标题合并 |
| "标题太短/误判"要靠合并补救，靠的是长度阈值不是语义 | Unstructured `combine_text_under_n_chars`（默认等于 `max_characters`，可设 0 关闭） | 文档原话是 "A remedy to over-chunking caused by elements mis-identified as Title elements" |
| 合并只能向上、不能把新章节的起始块并进上一节 | PyMuPDF 2.x `respect_section_starts=True` + `min_tokens=120` | 新章节起始块永不向后合并，太短的节按 token 下限向上合并 |

至于"同名相邻页合并""按 `3.1/3.2/一、` 编号切""层级只取前两层"，本轮**没有找到任何库的官方实现**，属于自研，放在 §11。

一个必须写进设计的事实：本课件的书签全是 level 1，层级只能从 `Slide N:` 之后的编号（`3.1`）或结构树角色（`H1` 仅 1 个、`H2` 56 个）推。若按编号切两级，"3 章 → 3.1 节"要靠标题文本里的 `\d+\.\d+` 正则，容错要单独设计。

### 8.2 一节太长 / 太短

| 情况 | 现成取值 | 出处 |
|---|---|---|
| 节内再切的上限 | 400 token（PyMuPDF 默认）、512 token（LlamaIndex 中间层）、200–400 token（Chroma 最优） | 见 §1.4 |
| 节太短的合并下限 | 120 token（PyMuPDF `min_tokens`）、500 字符（Unstructured `max_characters`） | 同上 |
| 极小粒度兜底 | 128 token（LlamaIndex 最细层） | `HierarchicalNodeParser` |

我们的课件每页文本长度中位 197 字符、最大 1022 字符（57 页实测），一节 1–5 页就是 200–1000 字符。所以"半页的节要不要并"在本语料里是常态而不是边界情况：如果按"每页标题一个知识点"，**大量知识点会只有几十到一百多字**。

### 8.3 切短了会不会伤检索，要不要父子块

会受影响，公开评测里有直接证据：Chroma 报告里 200 token 块的 precision/IoU 最高，但 recall 与 400 token 近似（88.1 vs 89.5）；切的更碎不提升 recall，只提升 token 效率。他们的解释是 "recall could reach a maximum before relevant information is diluted within chunks"。

父子块（小块检索、父块喂模型）在三个地方已经是成品模式：

| 模式 | 出处 | 关键点 |
|---|---|---|
| 分层节点 2048/512/128 + PARENT/CHILD 关系 | LlamaIndex `HierarchicalNodeParser` | 一棵树上多粒度，检索叶子、回填父 |
| 小块检索、按 `element_ids` 找回更大的块 | PyMuPDF 2.x cookbook recipe 5 | 用共享的 element id 把小块映射到 1200 token 的大块 |
| 命中的块 → 所属 section 的完整文本 | PyMuPDF 2.x cookbook recipe 6 | `section.text` 包含嵌套子节，索引父节会重复内容，要自己选层级 |
| 相邻块拼接 | PyMuPDF 2.x cookbook recipe 4 | 前后各取 2 块，可能跨节 |

另有两条"不改切分也能补上下文"的路子：late chunking 用长上下文编码器先编码整篇再池化出块向量 `[论文]` <https://arxiv.org/abs/2409.04701>；RAPTOR 递归聚类摘要建树 `[论文]` <https://arxiv.org/abs/2401.18059>。两者都要换 embedding 模型或加摘要 LLM，超出我们当前范围。

---

## 9. 一张表把"PDF 结构从哪来"排完

| 来源 | 覆盖率（27 个上传件） | 能给出的层级 | 稳定性 | 依赖 | 我们的结论 |
|---|---|---|---|---|---|
| `get_toc()` 书签 | 10/27 | 名义上任意级，本课件全 1 级 | 标题质量好，53–57/57 与页内文本吻合 | 无 | 有就用，权重最高 |
| `TEXT_COLLECT_STRUCTURE` 结构树 | 20/27 tagged，其中至少 3 个可读出标题角色 | 角色名 `H1..H6`，真实层级 | 需实测基线，官方无成文说明 | 无（1.28 内置） | 首选，无书签时靠它 |
| 字号 / 字体 | 全部文本型 PDF | 需自己聚类成级 | 本课件页内最大字号 57/57；全局阈值不稳 | 无 | 兜底 |
| 扫描件 OCR | 未知（本机无 OCR 依赖） | 无（OCR 丢字号） | 慢约 1000 倍 | Tesseract / RapidOCR + opencv | 只做诊断标记，不自动跑 |
| layout 模型 | 未测 | 版面 + 阅读顺序 + 标题框 | 未验证 | torch 系或 AGPL 的 pymupdf-layout | 不引入 |

---

## 10. 与我们现有实现的对照

现状（`backend/parsers/`）：

| 位置 | 现状 | 与调研结论的差距 |
|---|---|---|
| `pdf_parser.py:56-61` | 逐页 `page.get_text()` → `_split_text` | 完全没有结构信号；页边界是唯一的天然边界 |
| `base.py:37-42` | `CHUNK_SIZE=800` 字符、`CHUNK_OVERLAP=100`、`MIN_CHUNK_SIZE=300` | 落在 Chroma 评测的"块偏大"一侧；overlap 跨所有边界，包括标题边界 |
| `docx_parser.py:43-47` | 所有段落拼成一整段再切 | 丢弃了 `style.name` / `w:outlineLvl` 这个唯一可靠的结构信号 |
| `ParsedChunk` | 字段只有 `content/page_number/chunk_index/metadata` | 没有 `heading_path`，检索结果无法按节定位、无法做父块回填 |
| `storage/models.py` 的 `Chunk` | 有 `page_number`，无标题字段 | 同上 |

---

## 11. 我的推断（不是事实）

以下内容本轮没有一手来源支撑，属于判断，落地前需要自己验证。

1. **"800 字符块"对中文课件偏大。** 中文一个字通常约一个 token，800 字符 ≈ 600–800 token，接近 Chroma 评测里表现最差的那一档（800/400）。建议节内子块先按 300–500 字试，用我们自己的检索评测校准，别照抄。
2. **breadcrumb 应该进 embedding 文本，不只是 metadata。** 依据是 Anthropic 只在"拼进文本"的条件下拿到增益，metadata 单独这条路他们没测。代价是每块多 10–30 token 预算，LlamaIndex 的扣减法可以照抄。
3. **"同名相邻页合并"在 slide 课件里是错的规则。** 连续 3 页都叫"3.1 词法分析"时它们是同一节的不同页，应该合并；但 `Slide N:` 前缀会让标题永远不同名，所以正确的做法是先剥掉 `Slide \d+:` 前缀再比。这条完全来自对实测数据的观察，没有库依据。
4. **按 `3.1` 编号切两级是可行的。** 本课件 57 条书签里能稳定看到 `3.1` 形式编号，`3 章 → 3.1` 两级可以用正则重建，但要对没有编号的页（封面、目录、习题）单独处理。未验证其他课程是否同构。
5. **"半页节"不该合并，应该允许它小。** 一个 slide 就是一个语义单元，合并两个不同知识点会污染"一题一知识点"的溯源。这与 Unstructured 的 `combine_text_under_n_chars` 取向相反，理由是我们的下游是出题而不是问答。
6. **结构树比书签更值得投入。** 覆盖率 20/27 vs 10/27，而且 tagged 里确实能读出标题。书签该用，但不该当唯一路径。
7. **`TEXT_COLLECT_STRUCTURE` 的稳定性未知。** 官方没写它，版本升级时可能变形状。建议封装成一个函数并在测试里放一份期望的快照，升级 PyMuPDF 时能立刻发现断裂。

---

## 12. 对 final-speedrun 的具体建议

### 必做（收益明确，代价小）

| # | 建议 | 理由 | 代价 |
|---|---|---|---|
| 1 | PDF 结构按优先级取：结构树 → 书签 → 字号 → 无结构回退 | 书签只覆盖 10/27，结构树覆盖 20/27 且能在无书签文件上给出标题；字号规则在真实课件 57/57 复现 | 约 100–150 行解析代码 + 一份快照测试；无新依赖 |
| 2 | `ParsedChunk` 与 `chunks` 表加 `heading_path`（TEXT 或 JSONB） | 出题要按知识点溯源，检索结果要能显示"来自 3.1 节"；没有这个字段，结构解析白做 | 一次 migration + 检索 SQL 多返回一个字段 |
| 3 | 切块对齐到节边界，节内再递归；**跨节不加 overlap** | Unstructured / PyMuPDF 的默认行为都是"边界优先，overlap 只用于硬切超长元素"；Chroma 评测里 overlap 拉低 IoU | 改 `_split_text` 的调用方式（按节进、按节出），overlap 只在节内生效 |
| 4 | 块文本前拼 breadcrumb（`章节 > 小节`）再 embedding | Anthropic 实测 5.7%→3.7%；PyMuPDF 官方 `tagged_content` 同一做法 | 每块多 10–30 token；块预算要从 embedding 上限里扣（照 LlamaIndex 的扣减法） |
| 5 | DOCX 用 `w:outlineLvl` + `style_id` 判标题，`style.name` 只作兜底 | 官方文档说内置样式在文件里存英文名；`outlineLvl` 与语言无关 | 很小的改动，但要读 XML，不能只用 python-docx 的高层 API |
| 6 | 用本课件的 57 页当回归样本，断言"解析出的节数 = 57 且标题文本吻合" | 现有 57/57 是实测基线，能立刻抓住升级断裂 | 一个测试文件 + 一份 fixture 快照 |

### 可选（有收益，但要额外条件）

| # | 建议 | 理由 | 代价 |
|---|---|---|---|
| 7 | 父子块：小块检索、整节（父块）喂模型 | PyMuPDF 官方 cookbook 的 recipe 5/6 就是"小块检索 + 按 element / section 回填大块"；我们的节天生就是父块 | 多一次查询或一次 join；存储翻倍（节级块 + 节内块） |
| 8 | 节太短的下限（如 < 120 token 才向上合并）与节太长的上限（先 400–500 token） | PyMuPDF 400/120、LlamaIndex 512、Chroma 200–400 三个来源交叉 | 两个常量 + 一次 A/B；不做也能跑 |
| 9 | 扫描件诊断：每页文本长度 + 图片覆盖比例，产出"疑似扫描件"标记 | 本机无 OCR 依赖；先给用户提示比默默抽出空文本好 | 一个诊断函数，不改变解析主流程 |
| 10 | 升级 PyMuPDF 到 2.x 直接用 `to_chunks()` | 收益大：`section_path`、`tagged_content`、`diagnostics`、父子块一次到位 | 1.28 → 2.2 跨度大，API 要重测；`pymupdf-layout` 是 AGPL 或商业授权，需先做许可决策 |

### 不做

| # | 不做的事 | 理由 | 代价（做了会付的） |
|---|---|---|---|
| 11 | 引入 Docling / marker / Unstructured `hi_res` | 我们只要标题层级，结构树和字号已覆盖；模型带来的版面/表格能力当前无用 | 几百 MB 依赖、CPU 每份数秒到数十秒、Windows 安装摩擦、中文效果无本机数据 |
| 12 | SemanticChunker 类语义切分 | 论文结论是成本换不来稳定增益；默认句子正则不适用于中文；我们的边界本来就已知 | 每份文档一遍 embedding、阈值要重新标定 |
| 13 | 全量自动 OCR | 慢约 1000 倍；OCR 后无字号信息，标题推断失效；本机需新增系统依赖 | 单份 57 页课件的处理时间从秒级变成分钟级 |
| 14 | 用书签当唯一结构来源 | 27 个上传件里只有 10 个有书签 | 超过六成的课件退化成"无结构切块" |
| 15 | 用固定 pt 阈值判标题 | 本课件 24pt 与 28pt 都在当正文用，2412 字的 28pt 会被误判成标题 | 大量假标题，知识点爆炸 |

---

## 13. 还没查清 / 需要补的信息

| 缺口 | 影响 | 怎么补 |
|---|---|---|
| 真实中文 DOCX（WPS / 中文 Word 导出）的 `w:name` 到底是 `标题 1` 还是 `heading 1` | 决定要不要加中文样式名分支 | 找 2–3 份老师发的真实 docx 实测 `styles.xml` |
| 目标 embedding 模型的 tokenizer 与输入上限 | 决定块大小与 breadcrumb 预算 | 查我们 `EmbeddingService` 用的模型文档 |
| 中文多栏课件的实际失败率 | 字号推断的可靠性边界 | 找几份双栏讲义实测 |
| `TEXT_COLLECT_STRUCTURE` 在 1.24–1.28 各版本的行为是否一致 | 决定 requirements 下限要不要抬 | 装 1.24 跑同一份样本对比 |
| 出题模块对"一个知识点"的期望字数（一题一知识点意味着多长的上下文） | 决定节内切块粒度 | 看 `docs/quiz-gen-from-materials.md` 的取样实现，或直接定一个基线做 A/B |
| 是否接受 AGPL（`pymupdf-layout`）或愿意买商业授权 | 决定能不能走 §3.4 的升级路线 | 产品/许可决策，不是技术问题 |
