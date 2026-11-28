# PDF 里的图：业界怎么抽、怎么存、怎么用 · 专项调研

> 状态：一手来源调研，2026-11-26。上游是 `docs/research/research-pdf-industry-practice.md`（那份里图只是顺带一句），本篇只讲图。
> 方法：官方文档、官方仓库、官方 blog、官方生成的 API 参考。每条给链接并标 `[官方]` / `[开源]` / `[论文]` / `[第三方]`。查不到写「未公开」。宣传语不写，只写机制。判断集中在 §5，与事实分开。
> 目的：给 S2（把每页的图裁出来落盘）一个外部对照，看我们三条路线在业界有没有对应的做法。

---

## 0. 结论（七条）

1. **「整页渲染」是所有家的共同底座，裁不裁才是分歧。** 解析服务认的都是渲染后的页面图，图的边界来自版面模型；产品层里唯一公开机制的 Claude 停在整页那一步，不裁。所以问题不是「整页派 vs 裁剪派」，而是「要不要把图当独立对象引用」。
2. **唯一把「三种图来源」写进 API 的是 LlamaParse。** 它的 `images[].category` 明分 `screenshot`（整页渲染）、`embedded`（文档内嵌的图片文件）、`layout`（从页面上裁下来的图），并各给页坐标 `bbox`。这三类正好是「整页 / 内嵌原图 / 图区裁剪」，与我们的路线一一对上。
3. **矢量图没人真的去解析。** 要给「图区」的解析服务，全都靠「页先渲染成位图」把矢量问题绕过去（例外只有 Unstructured，它给的是内嵌图像对象的 base64，见 §1）；PyMuPDF 维护者也是同一句话：`get_drawings()` 给的是路径字典，不是图片，要图就自己拿 cluster 矩形当 clip 渲。**没有一家公开说它解析矢量图元。**
4. **图的判定一律是版面模型，只有 PyMuPDF 没有。** Docling、marker、Azure、AWS、Google 都有「figure / picture」这个版面角色；PyMuPDF 只能给「这页有哪些图块与矢量路径」，judgement 得自己写。
5. **caption 是「关联」不是「字段里的文本」，而且图框通常不含 caption。** Azure 最明确：`figures[].caption` 与 `elements` 是分开的属性，v4.0 起 figure 的 bounding region「只含核心内容，排除 caption 与脚注」。Docling 的 picture caption 是指向 `texts` 的引用；marker 把 `Caption` 做成独立块类型。
6. **原始字节只有两处给：内嵌位图路径与「只要原图」的场景。** LlamaParse 的 `embedded` 类别、PyMuPDF 的 `extract_image(xref)`。其余全是渲染图，分辨率由调用方定（Docling 的 `images_scale`，PyMuPDF 的 `dpi`）。Claude 甚至建议**降采样内嵌图片**来省上下文。
7. **产品层依旧几乎不公开。** Gemini Notebook 官方只说「能理解 PDF 里的文本、图像、图表，并会引用相关图像」，怎么抽未公开。ChatGPT、Perplexity 本轮未见任何与图有关的机制说明。

---

## 1. 总表：十一家，六个问题

| 对象 | 图的来源（位图/矢量） | 怎么判「这里是图」 | 裁不裁 | caption | 存什么 / 尺寸 | 坐标与页码 |
|---|---|---|---|---|---|---|
| **LlamaParse** | 都处理：渲染页兜住矢量 | 版面模型 | **裁**。三类输出：`screenshot` 整页、`embedded` 内嵌原图、`layout` 图区裁剪 | items 里的 `ImageItem` 带 `caption` | 文件（PNG 等）经 `presigned_url` 下载，`output_options.images_to_save` 选哪类 | `bbox` = x/y/w/h 页坐标；页数组 `page_number` |
| **Docling** | 都处理：从页面渲染裁 | 版面模型（DocLayNet）给 `PictureItem` | 裁 | 有，但 caption 是指向 `texts` 的引用，不是本字段文本 | PNG 落盘或 markdown 内嵌/引用；分辨率由 `images_scale` 定（1.0 ≈ 72 DPI） | 每个 item 带 `prov`（`page_no` + `bbox`） |
| **Unstructured** | 位图（内嵌图像对象） | 版面模型，需 `hi_res` 策略 | 不给裁好的文件；给 base64 | 未见 caption 字段 | `metadata.image_base64`（要 `extract_image_block_to_payload`）或落盘 | `page_number` + `coordinates` |
| **marker** | 都处理：版面在渲染页上做 | 版面模型 / VLM | 裁 | 有，`Caption` 是独立块类型 | 图存 markdown 同目录并写链接；JSON 里 `images` 是 base64 字典；`--use_llm` 时图被替换成描述 | block `polygon` 四角坐标 |
| **Azure DI Layout** | 都处理：页先渲染 | 版面模型（geometric role `figures`） | **裁**，服务端生成 | **有**：`caption` + `elements`（相关段落 id） | `output=figures` 才生成裁剪图，走 `/analyzeResults/{resultId}/figures/{figureId}` | `boundingRegions`（页码 + polygon）；figureId 约定 `{pageNumber}.{figureIndex}` |
| **AWS Textract** | 都处理：位置来自版面 | Layout 模型（`LAYOUT_FIGURE`） | **不裁**，响应里没有图像字节 | 无 | 无 | `Block.Geometry`（BoundingBox + Polygon）+ `Block.Page` |
| **Google Document AI** | 见下 | `Page.visualElements`（非文本视觉元素） | 不裁 | 未见 | 响应里没有裁好的图 | `layout.boundingPoly` + 页级 `layout` |
| **PyMuPDF** | 位图 + 矢量路径分别给 | **不判**。只列图块与路径 | 调用方自己渲 | **无** | 原图字节 `extract_image(xref)`，或按 `dpi` / `clip` 渲 | `bbox`、`transform`、`page.number` |
| **Claude** | 都处理：整页转图像 | 不判 | **不裁**，每页一张图 | 无（官方称不能引用 PDF 内的图像） | 每页图像 + 该页文本一起进上下文 | 引用带 1 起的页区间 |
| **Gemini Notebook** | 未公开 | 未公开 | 未公开 | 未公开 | 未公开 | 引用可跳到相关图像；页码未公开 |
| **ChatGPT / Perplexity** | 未公开 | 未公开 | 未公开 | 未公开 | 未公开 | 未公开 |

读表只读一行：**有版面模型的家都会裁，没版面模型的家（PyMuPDF、Claude）都不裁，差别只在于裁了之后有没有坐标能定位回去。**

---

## 2. 三条特别要查清的事实

### 2.1 矢量图：没有一家公开说它解析矢量图元

- **唯一的官方口径是「渲染绕过」。** PyMuPDF 维护者在仓库讨论里说得最直白：矢量图由很多原子绘制命令组成，它们**不是图片，因此不能作为图片抽取**；`get_drawings()` 给的是字典，要图就把 `cluster_drawings()` 返回的矩形当 `clip` 去渲 `get_pixmap()` `[开源]` <https://github.com/pymupdf/PyMuPDF/discussions/4930>、<https://github.com/pymupdf/PyMuPDF/discussions/3508>。
- **Docling 的机制同一条路。** `generate_picture_images=True` 后 `PictureItem.get_image(document)` 取的就是 `images_scale` 指定的页面渲染分辨率下的裁图 `[官方]` <https://docling-project.github.io/docling/_generated/examples/export_figures/>。版面模型看的是渲染页，所以流程图、曲线也被当成 picture 框出来。
- **Claude 的建议反向印证。** 官方说「因为每页都按图像处理，降采样内嵌图片也能缓解上下文压力」 `[官方]` <https://platform.claude.com/docs/en/build-with-claude/pdf-support>——它根本不分位图与矢量。
- **未见公开说明**：任何一家承认自己解析直线/曲线/填充路径来重建图形语义。

### 2.2 扫描件与电子文档：能同一套流程，因为判断依据都是渲染页

- 一家一套流程通吃的证据：Azure、Textract、Google、Docling、marker 的输入都是「页的图像」，扫描件与电子文档在服务内部没有分叉 `[官方]`（Azure 输入要求那节把 PDF 与 JPEG/PNG 并列，页面单位都是「1 页 = 1 页」<https://learn.microsoft.com/en-us/azure/ai-services/document-intelligence/prebuilt/layout?view=doc-intel-4.0.0>）。
- 差别只在 **bbox 从哪来**。扫描件：版面模型框出「一大块是图」；电子文档：也可以走二进制里的内嵌对象（LlamaParse 的 `embedded`、PyMuPDF 的 `get_images` / `extract_image`）。
- 所以「同一套流程」成立的前提是**流程从渲染页开始**。反过来，只走二进制对象（`extract_image`）的流程对扫描件是有效的（扫描页就是一张大图），但对电子文档里的矢量图完全失效。我们探针实测的 57 页 Chapter 03 抽不到 0.10MB 以上，就是这条。

### 2.3 图文混合页：切图区 = 版面模型的活，PyMuPDF 做不到

- **有模型的**：Docling 的 `pictures` 与 `texts` 是并列内容类型，阅读顺序由 body 树表达 `[官方]` <https://docling-project.github.io/docling/concepts/docling_document/>；Azure 把「文本 / 表格 / 图 / 选择标记」列为 geometric roles `[官方]`；Textract 的 `LAYOUT_FIGURE` 与 `LAYOUT_TEXT` 是同一层元素，按隐含阅读顺序返回（左到右、上到下，多栏先走完左栏）`[官方]` <https://docs.aws.amazon.com/textract/latest/dg/layoutresponse.html>。
- **没模型的**：PyMuPDF 只能给「这页有哪些图块 bbox」（`get_image_info`）和「这页有哪些矢量路径」（`get_drawings`）。正文与图区谁压谁、哪块是正文里的示意图，没有官方手段。
- **这就是我们路线 C 的位置**：它试图用几何规则替代版面模型，去解一个业界统一交给模型的问题。

---

## 3. 逐家机制摘录（只写官方说清的）

**LlamaParse。** 图与图表分两条路走：一条是「专门的图表解析」，把柱状/折线/饼图读成 items 树里的表格，让模型读数字而不是读像素；另一条是「图片输出」，把图本身存成文件 `[官方]` <https://developers.llamaindex.ai/llamaparse/parse/features/charts-and-figures/>。图片输出按 `category` 分三类：`screenshot` 是整页渲染、`embedded` 是文档里的内嵌图片文件、`layout` 是从页面上裁下来的图；每张带 `filename`、`content_type`、`bbox`（页坐标，x/y/w/h 取整）、`presigned_url`，由 `output_options.images_to_save` 决定存哪几类，要元数据得加 `expand=images_content_metadata` `[官方]` <https://developers.llamaindex.ai/llamaparse/parse/guides/response-format/>。items 树里图是 `ImageItem`，字段含 `caption`、`url`、`bbox` `[官方]` <https://developers.llamaindex.ai/reference/cli/resources/parsing/methods/get/>。分档默认值（agentic_plus 开图表解析）沿用前一份报告，本轮未复核。

**Docling。** `pictures` 与 `texts`、`tables`、`key_value_items` 并列，都是 `DocItem`，都能带 structure annotation；所有 item 有 bbox 与 provenance `[官方]` <https://docling-project.github.io/docling/concepts/docling_document/>。出图默认关，要 `generate_page_images` / `generate_picture_images` 显式打开，`images_scale=2.0`（≈144 DPI）时图更清楚；导出可以 PNG 落盘，也可以 markdown 内嵌 base64 或外部引用 `[官方]` <https://docling-project.github.io/docling/_generated/examples/export_figures/>。picture 的 caption 不是字段文本，而是指向 `texts` 的引用项（RefItem），仓库 issue 里点明过这一点 `[开源]` <https://github.com/docling-project/docling/issues/1298>；注解（例如 VLM 描述 `PictureDescriptionData`）挂在 `PictureItem.annotations` 上 `[开源]` <https://github.com/docling-project/docling/issues/256>。官方文档里我没有读到 caption 字段的正式定义，这条按「有，但是引用」记。

**Unstructured。** `Image` 是元素类型之一，元素有 `type`、`text`、`metadata`，metadata 通用字段含 `page_number`、`languages`、`parent_id`，坐标字段单列一节 `[官方]` <https://docs.unstructured.io/open-source/concepts/document-elements>。抽图要显式给 `extract_image_block_types`，再 decode base64 才能拿到图 `[官方]` <https://docs.unstructured.io/open-source/how-to/extract-image-block-types>。版面只有 `hi_res` 是模型策略，`fast` 是规则抽取、官方明说不推荐用于图像型文件，`auto` 按文档特征选 `[官方]` <https://docs.unstructured.io/open-source/concepts/partitioning-strategies>。第三方教程都说 `image_base64` 只在 `extract_image_block_to_payload=True` 时才有——这符合官方参数语义，但我没读到官方逐字说明，标 `[第三方]`。

**marker。** 输出 markdown 时「图片链接会写进正文，图片存在同一目录」；`--disable_image_extraction` 关掉抽图，若同时开 `--use_llm`，图会被替换成描述 `[开源]` <https://github.com/datalab-to/marker>。JSON 输出里子块带 `polygon`（四角，左上起顺时针）与 `images`（块 id → base64） `[开源]` 同上。块类型里有 `Figure`、`Picture`、`PictureGroup`、`FigureGroup`，**还有独立的 `Caption` 块**——caption 与图是两块，靠结构关联。`page_stats` 记每页走的抽取方式（`pdftext` / VLM）。

**Azure AI Document Intelligence（Layout v4.0）。** `figures` 对象的键属性：`boundingRegions`（页码 + polygon）、`spans`（与正文的文本区间关联）、`elements`（相关或描述该图的文本元素/段落 id）、`caption`（有就给） `[官方]` <https://learn.microsoft.com/en-us/azure/ai-services/document-intelligence/prebuilt/layout?view=doc-intel-4.0.0>。**只有请求时带 `output=figures`，服务才生成裁剪图**，路径 `/analyzeResults/{resultId}/figures/{figureId}`，figureId 官方自称遵循「未公开的约定」`{pageNumber}.{figureIndex}`，figureIndex 每页从 1 重开。v4.0 起 figure 与 table 的 bounding region「只覆盖核心内容，排除相关 caption 与脚注」。这句是整篇里关于「caption 与图框分开」最明确的一句。

**AWS Textract。** `LAYOUT_FIGURE` 的定义是「表示图像在文档中的位置」，每个版面元素给两样东西：bbox，以及一串指向组件的 id（通常是 `LINE`）；`LAYOUT_LIST` 的 id 指向 `LAYOUT_TEXT`，版面元素也可以指向 `TABLE` 对象或键值对 `[官方]` <https://docs.aws.amazon.com/textract/latest/dg/layoutresponse.html>。**响应里没有图像字节，也没有裁剪图**，要图只能自己按 `Geometry` 从原页裁。官方未说明 `LAYOUT_FIGURE` 的子节点是什么。

**Google Document AI。** `Page.visualElements` 是「检测到的非文本视觉元素（复选框、签名等）」，每项有 `type`（字符串）、`layout`（含 boundingPoly 与 confidence） `[官方]` <https://docs.cloud.google.cn/ruby/docs/reference/google-cloud-document_ai-v1beta3/latest/Google-Cloud-DocumentAI-V1beta3-Document-Page-VisualElement>。`type` 的取值枚举未见官方公开。`Page` 另有整页渲染图字段 `image`，官方字段说明是「已去倾斜、去旋转、去畸变，使标注框可轴对齐」——这条我读的是从 proto 生成的客户端文档，标 `[第三方]` <https://docs.rs/googleapis-tonic-google-cloud-documentai-v1beta3/0.31.0/googleapis_tonic_google_cloud_documentai_v1beta3/google/cloud/documentai/v1beta3/document/struct.Page.html>。**官方文档里没看到「服务产出裁好的图文件」这条路**。

**PyMuPDF（我们手上这把刀）。** 三件工具的分工是官方划好的：
- `get_images()`：只列页面引用的、有 xref 的图；同一张图可能被多页引用，要自己去重 `[官方]` <https://pymupdf.readthedocs.io/en/latest/recipes-images.html>。
- `get_image_info()`：页面上**所有**图，含没有 xref 的内嵌（inline）图；维护者的原话是「判断一页到底有没有图，唯一的检查是这个，它空了就是真没有」 `[开源]` <https://github.com/pymupdf/PyMuPDF/discussions/2714>。inline 图在 `get_text("dict")` 里也会以 image block 出现（带 `bbox`、`extract_image`、`transform`） `[官方]` 同 recipes-images。
- `get_drawings()`：矢量路径的字典列表，**不是图片**；`cluster_drawings()` 才把邻近路径聚成矩形（默认容差 3 点），可以拿 cluster 矩形当 `clip` 渲 `[开源]` 上面两个讨论。
- 渲染侧：`get_pixmap(dpi=300)` 或 `get_pixmap(matrix=…, clip=…)`，`dpi` 参数会把分辨率写进图文件 `[官方]` recipes-images。
- **官方没有任何「这块是图」的判定，也没有 caption 关联。**

**Claude。** 每页转图像 + 抽该页文本，一起给模型；引用按句子切分，PDF 的引用带 1 起的页区间，官方同时写明**不能引用 PDF 里的图像** `[官方]` <https://platform.claude.com/docs/en/build-with-claude/pdf-support>、<https://platform.claude.com/docs/en/build-with-claude/citations>。图的处理停在整页，没有裁这一步。

**Gemini Notebook。** 官方 Workspace 更新（2025-04）说 NotebookLM「现在能理解 PDF 里的全部内容，包括文本、图像、图表」，可以拿多模态 PDF 当来源 `[官方]` <https://workspaceupdates-ja.googleblog.com/2025/04/notebooklm-notebooklm-plus.html?m=1&hl=ja>；2024-06 的上线 blog 说可以就来源里的图像、图表、示意图提问，「甚至会在回答中引用相关图像作为佐证」 `[官方]` <https://blog.google/intl/zh-tw/products/explore-get-answers/2024_06_notebook/>。**抽取机制未公开**：没说裁不裁、存不存、什么分辨率、给不给页码。

---

## 4. 我的判断（不是事实）

1. **「整页渲染」不是退路，是主干。** 五家解析服务里没有一家从二进制图对象出发去凑页面；它们都先把页渲成图，再从图上取区域。我们探针里「矢量图抽不到、inline 图抽不到、扫描件整页一张」这三个坑，在渲染起手的流程里根本不存在。
2. **所以真正稀缺的是 bbox，不是像素。** 图的像素谁都能渲；「这块像素是图不是正文」才是版面模型卖的东西。我们的 S2 拿到的图如果有 bbox 却没存 bbox，后面要「点角标跳原图」就得重算。
3. **`embedded` 这一类值得单独留。** LlamaParse 把「内嵌原图」与「页上裁的图」分成两类，说明这两类的用途不同：原图是无损证据，裁图是给人/模型看的样子。我们探针也观察到两条路的产物质量差很远（教材 433 张原图 vs 课件矢量图只能渲）。
4. **caption 别急着做。** 做 caption 的家全都有版面模型 + 元素树（Azure 的 `elements`、Docling 的 references、marker 的 `Caption` 块）。PyMuPDF 侧要做，只能靠「图框下方的文本块」这条自造规则，收益不明，风险是引入错关联。
5. **缩略到 512 和业界做法不一致，但可能是对的。** 业界给的裁图基本是「页渲染分辨率」（Docling 默认 72–144 DPI，Azure 原生页分辨率），而 Claude 反过来建议降采样。两边都不以「够不够看清一个流程图的小字」为目标。这一点我们只能自己用出题效果回测。

---

## 5. 只有 PyMuPDF、不想引入版面模型时，业界公认的做法是什么

先回答字面问题：**没有一家公开写过「只用 PyMuPDF 怎么抽图」的规范**。能拼出来的「公认做法」来自两条一手材料——PyMuPDF 维护者的两条讨论（什么 API 干什么、矢量怎么变图）与 LlamaParse 的三类图输出（哪些图值得分开存）。拼起来是四步：

1. **判「这页有没有图」用 `get_image_info()`，不用 `get_images()`。** 官方维护者原话：后者空了不代表页面上没图，inline 图没有 xref。我们探针实测 671 vs 1007 次引用、漏 336 次，是这条的量化版。
2. **出图统一走「渲染 + clip」**：位图用 `get_image_info()` 的 `bbox` 当 clip，矢量用 `cluster_drawings()` 的矩形当 clip，`get_pixmap(dpi=…)` 出图。这样位图区、矢量区、扫描页三种形态走同一条代码路径，只差 bbox 从哪来。
3. **原始字节只在需要无损时才 `extract_image(xref)`**，并接受它拿不到 inline 图（`ValueError: bad xref`）。
4. **不碰 caption、不碰矢量语义。** 没有一家在没有版面模型的情况下做过这两件事。

### 我们的三条路线在业界的位置

| 我们的路线 | 业界对应物 | 证据强度 | 备注 |
|---|---|---|---|
| **A 内嵌位图原图**（`extract_image`） | LlamaParse 的 `category=embedded`；PyMuPDF 官方 `extract_image(xref)` | 强，两家一手 | 唯一能拿到无损原字节的路；对 inline 图无效（我们实测 336 次） |
| **B 位图区渲染**（`get_image_info` bbox 当 clip） | LlamaParse 的 `category=layout`；Docling / Azure / marker 的「按 bbox 从页上取图」 | 强，机制同构 | 业界主流；差别只在 bbox 来自模型，我们来自 PDF 图块 |
| **C 矢量区渲染**（`get_drawings` 聚面积块当 clip） | **无直接对应**。最接近的是 PyMuPDF 官方的 `cluster_drawings()` + clip 渲染 | 中，只有维护者建议 | 业界要么整页渲（Claude / screenshot）、要么版面框（Docling / marker / Azure）。**没有一家用「面积阈值 + 长宽比」切矢量块** |

一句话：**A 与 B 在业界都有明确对应，C 只对应到「PyMuPDF 官方的聚类函数」这一层，再往上的判定逻辑是我们自己发明的。**

---

## 6. 还没查清

| 缺口 | 影响 | 怎么补 |
|---|---|---|
| Google Document AI 是否产出裁剪图、`visualElements.type` 的取值 | §1 的 Google 行只能写「不裁、未见」 | 官方 REST `Document` 页被导航挤爆，需渲染后读或读 proto 原文 |
| Docling `PictureItem` 的 caption 字段是否在 docling-core 里已正式定义 | §3 的 Docling 条只能标「引用，非字段」 | 读 `docling_core/types/doc/document.py` 的 `PictureItem` 定义 |
| Unstructured `Image` 元素是否只在 `hi_res` 出现、`image_base64` 的开关名 | §1 的 Unstructured 行留了 `[第三方]` | 读 `unstructured/partition/pdf.py` 的 docstring |
| LlamaParse 图表解析在哪一档默认开、`images_to_save` 的默认值 | 决定「按页付钱」值不值 | 官方 tiers 页与 response-format 页正文（本轮被导航截断） |
