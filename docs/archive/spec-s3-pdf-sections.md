# S3 施工单：PDF 按节（结构提取 + 每页挂节）

> 2026-11-27。上游：`docs/research/research-structure-chunking.md`、`docs/research/research-pdf-industry-practice.md`、`docs/probe/phase0-corpus-structure.md`、`docs/interface-chunks-to-quiz.md`、`docs/archive/spec-s1-structured-chunking.md`。
> 状态：待评审。本单所有数量级都是本机实测（`pymupdf 2.1`、`backend/uploads/files` 下 30 份 PDF），测量脚本是一次性只读探针，没有落盘。
> 一句话：**给 PDF 的每一页贴上「它属于第几节 + 这节的 heading_path」，切块逻辑一行不改。** 做完之后 Q 线的 `list_sections`（`services/quiz_generation_service.py:1443`）对 PDF 才有行。

---

## 0. 决策速览

| 项 | 决定 | 一句话理由 |
|---|---|---|
| 结构来源顺序 | 结构树 → 书签 → 无 | 实测树覆盖 18/30 条记录，书签 14/30，其中 13 条两者都有 → 书签只在 1 份文件上是唯一来源（附录 A） |
| 节边界的精度 | **页** | 两个来源能给出的边界天生是页级；页也是 `page_number` 这个引用锚点的粒度 |
| 切块 | 不变（逐页 `_chunk_spans`） | 块数、文本、页码逐块等于今天，只多两列 |
| 复用的闸门 | S1 的 1/2/3/4 原样 | 唯一改动是闸门 2 加「标题 ≥2 字」的下限 |
| `structure_source` 新值 | `tree` / `toc` | 接口文档 §1 已经把这两个值留好了，不用改接口 |
| 迁移 | **不需要** | 021 的四列类型装得下（逐列核对见 §2.9） |
| `chunker_version` | PDF 写 **3**，DOCX/MD/TXT 继续 2 | S4 按版本号算待办，S1 时代切出来的 PDF 必须能与本单的区分开 |
| 老文件 | 不回填 | 读侧 `section_idx IS NULL` 就是「按页」，Q 线已有这条分支 |
| `to_chunks()` | 不用 | 实测把项目符号当标题（57 页课件 84 个标题里 26 个是 `#### ◼ ...`），且慢 20 倍 |

---

## 1. 目标与边界

### 1.1 目标

PDF 入库时写出 `chunks.section_idx`、`chunks.heading_path`、`files.structure_source`，让「有标签按标签、没标签按页」这个二元策略对 PDF 成立。

**可验证的成功标准**（不是「看起来有节了」）：

1. 有结构的 PDF：每块都有 `section_idx`，且块所属页属于该节的页集合；
2. 无结构的 PDF：`section_idx` 全 NULL、`structure_source='none'`、**块数与每块文本逐块等于今天**；
3. 有结构的 PDF：块数与每块文本也等于今天（本单只加标签，不动切点）。

### 1.2 不做

- 出题（Q 线）、抽图（S2）、DOCX/Markdown/TXT（S1 的成果）
- **第 4 档「内容页识别」**（靠第一页写着 `Chapter 9` + 主题清单来推章节）：不做，这是分类错误。结构提取的定义是从 PDF **自带的明文元数据**（书签、结构树）取边界，不需要模型理解；「内容页」只是普通文本，要用它就得让模型读懂再判断，还要把主题名回匹配到页码——那是内容理解 + 内容匹配，不是结构提取。它归 Q 侧「文件级知识点提炼」的可选加速步骤，与 S3 无关。
- 字号推断标题、OCR、版面模型（调研已否，`plan-structure-chunking.md` §4）
- 老文件重切（S4）；**注意**：上传去重按 `(user_id, sha256, category)`，所以 S3 上线后用户把同一份 PDF 再传一次也**拿不到节**（命中旧行、直接短路返回），这是 S4 的必要性，不是本单的 bug
- 检索侧多返回字段（`storage/vector_store.py:96-117` 的 SELECT 不含两列，S1 也没加，不在本单范围）
- 页内切节（同一页出现两个节边界时只认一条，见 §2.6）

---

## 2. 设计

### 2.1 核心形状：页是唯一物理边界，节是页的标签

本单的中心决定只有一句：**每页整页归一个节，节 = 它覆盖的页的并集；块仍然逐页切。**

三条好处，都是免费的：

1. **块不跨页**（今天的性质，一行代码都没动）；
2. **块不跨节**：节由整页组成，页内的块不可能跨到别的节；
3. **块数、文本、页码逐块等于今天**：走的是同一个 `_chunk_spans`（`parsers/base.py:143`），只是外面多套一层 `(section_idx, heading_path)`。

为什么不是「先算节区间，再在节内切 400 字」：

- 那样块会跨页。`page_number` 只能记节的首块那一页，引用定位从「精确到页」退化成「精确到节的开头」——而页号是 S2 页图、前端跳原文、`sources` 帧的唯一锚点。`plan-structure-chunking.md` §1 的「页边界：不跨页合并」就是这条。
- 那样会改每块文本，S3 就失去了「只加标签」这条可以用机器验证的承诺，等于把一个纯加法改动变成一次重切。
- 而且没有额外收益：Q 线按 `(file_id, section_idx)` 分组（`quiz_generation_service.py:1459-1471`），它要的是「这块属于哪节」，不是「这节拼起来是一段多长的文本」。

代价写在明处：**节边界的精度等于页边界**。文本型教材里一页出现两个节（一页讲完 3.2 又开 3.3）时，S3 只认一条标题，那一页的正文全归前一节或后一节。本语料里这个代价目前为零：所有给出标题的页都是「一页一个标题」；唯一真有密集小节的那份（441 页教材，47 页有 2–4 条书签）是扫描件，441 页里只有 9 页有文本层（§附录 A）。将来有文本型教材时再单独做（§7 R6）。

### 2.2 数据形状

新文件 `backend/parsers/pdf_structure.py`：

```python
@dataclass(frozen=True)
class PdfSection:
    index: int              # 0 起，文件内顺序
    heading_path: str       # "" = 这一节前面没有标题（封面 / 习题页 / 书前的广告页）
    pages: tuple[int, ...]  # 1 起，升序、连续

@dataclass(frozen=True)
class PdfStructure:
    source: str                       # "tree" / "toc" / "none"
    sections: tuple[PdfSection, ...]  # source=none 时是 ()
    headings: int = 0                 # 抽到的标题条数（诊断）
    gate: str = "ok"                  # "ok" / "no_signal" / "min_headings"
                                      # / "repeated" / "long_heading" / "failed"
                                      # （long_heading 只是丢了单条标题，不降档）
```

两条硬不变量（测试直接断言）：

1. `source != none` 时，`PdfSection.pages` 的并集 **等于** `range(1, pages+1)`，不重不漏；
2. `source == none` 时 `sections == ()`，调用方走今天那条逐页路径。

为什么 `PdfSection` 不带 `.text`：`base._split_sections`（`parsers/base.py:119-141`）是按 `.index` / `.heading_path` / `.text` 鸭子类型调用的，并且它的签名只有一个 `page_number` 参数套住全体块。如果 `PdfSection` 也有 `.text`，某个后来的人会把它传给 `_split_sections`，结果**所有块都写同一个页码**（PDF 一节跨多页），而且是静默的——没有异常、没有日志，只有引用跳错页。形状不同，误用就是 `AttributeError`。

### 2.3 三档来源与闸门

| 顺序 | 来源（`structure_source`） | 可用判据 | 用的闸门 | 不满足时 |
|---|---|---|---|---|
| 1 | 结构树（`tree`） | `doc.markinfo.get("Marked")` 或 catalog 有 `StructTreeRoot`；页内 `std ∈ {H1..H6, Title}` 的标题 ≥ 3 | S1 闸门 1/2/3 | 降到书签 |
| 2 | 书签（`toc`） | `doc.get_toc()` 里合法条目 ≥ 3（剥前缀后非空、`1 ≤ page ≤ pages`、≤80 字） | S1 闸门 1/2/3 | 落到 `none` |
| 3 | 无（`none`） | —— | —— | `sections=()`，走今天逐页切块 |

S1 的四道闸门在 `parsers/structure.py`：常量 `MIN_HEADINGS=3` / `MAX_HEADING_CHARS=80` / `REPEAT_HEADING_RATIO=0.6` / `MIN_COVERAGE=0.5`（`structure.py:55-58`），实现是 `_assemble`（`structure.py:152-177`，跑闸门 1/3）与 `resolve_source`（`structure.py:185-213`，跑闸门 4）。

**只有三档，不加第四档。** 判据的边界是「这信号是不是 PDF 自带的明文元数据」：书签是明文元数据，结构树角色是明文元数据，两者都不需要模型理解；第一页的主题清单不是（那要模型读懂再回匹配页码）。这条边界同时决定了实现不能引入任何模型调用——所以 S3 的 diff 里不会出现 `llm/` 的任何东西。

**闸门 1/3 直接复用、闸门 4 直接复用；闸门 2 加一条 PDF 侧下限。**

- 闸门 1（标题数 < 3 → 整份 none）：原样。为什么不是「≥5 或按页数比例」：S1 定 3 是为了挡住「两三个标题把 90% 正文塞进第一节」的那类垃圾；PDF 这边同一份垃圾会被闸门 4（覆盖率）再挡一次，两条判据叠加已经够，再加第三条阈值没有人能说清谁先触发。
- 闸门 2（单条标题 ≤80 字）：原样，另加**标题文本去掉空白后 ≥2 字**。为什么：结构树里 `/Lbl`（项目符号 `◼`）、幻灯片页码行（`3.7`）很容易被标成标题角色；S1 的 DOCX/Markdown 没有这种输入，所以 S1 不需要这条。为什么不是「过滤纯数字」的正则：长度下限 2 已经覆盖 `3`（1 字）而放过 `3.1`（2 字，是真编号），再加正则只多一条要维护的规则。
- 闸门 3（同名标题 ≥60% → 判页眉，整份降级 none）：原样。任务书里提的「同一标题出现在 ≥60% 的页」**不需要单独实现**——因为本设计一节一页，`同名标题数 / 标题总数` 与 `同名标题数 / 有标题的页数` 在语料上是同一个数。为什么不是两条都写：两个分母不同的近似判据，调参时没人能说清哪条先触发；真要防的形态（每页页眉被标成 H1）在这两条判据下同时触发。
- 闸门 4（有 `heading_path` 的块 <50% → 记 `structure_low_coverage`，`structure_source` 降 `none`，但不清已抽到的 `heading_path`）：在切块之后由 `resolve_source` 照旧跑，PDF 与 DOCX 走同一个函数。

**闸门只决定「整份要不要结构」，不决定「哪几条标题被采纳」**：单条不合格的标题当正文处理（`gate=long_heading` 只记账），这一点与 S1 的 `_assemble` 一致。

闸门 3 的判定本身是 `Counter(titles).most_common(1)` 四行。**不 import `structure._repeats_too_much`**（它是私有名），也不为了复用把它重命名成公开：为 4 行代码去改 S1 已评审合入的文件，重新评审的成本大于收益。两条实现的等价性用一条跨格式用例钉住——同一组重复标题喂给 DOCX 与 PDF，两边必须同时降为 `none`（§4.1 最后一条）。

### 2.4 结构树怎么读（`_tree_headings`）

```python
_TREE_FLAGS = fitz.TEXT_COLLECT_STRUCTURE | (
    fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES
)
_ROLE_LEVEL = {"H1": 1, "H2": 2, "H3": 3, "H4": 4, "H5": 5, "H6": 6, "Title": 1}


def _tree_headings(doc, page_texts) -> list[tuple[int, str, int]]:
    """(level, text, page) 按文档顺序返回；一页最多一条。"""
```

要点：

1. **flags 这么选是有实测依据的**。同一个 91 页文件，只跑 dict 解析：

   | flags | 耗时 | 备注 |
   |---|---|---|
   | `TEXT_COLLECT_STRUCTURE` alone | 0.06 s | 最快，但不保空白/连字 |
   | `TEXT_PRESERVE_WHITESPACE \| TEXT_COLLECT_STRUCTURE` | 0.11 s | 丢 `TEXT_PRESERVE_LIGATURES` |
   | `TEXTFLAGS_DICT & ~TEXT_PRESERVE_IMAGES \| TEXT_COLLECT_STRUCTURE` | 0.06 s | **选它**：保住 dict 的默认语义，又不解码图片 |
   | `TEXTFLAGS_DICT \| TEXT_COLLECT_STRUCTURE` | 0.88 s | 慢 14 倍：`TEXT_PRESERVE_IMAGES` 会把每张图解码进 dict，而结构模式下顶层块全是 `type==2`，图根本不会出现（实测即如此） |

   为什么不用 `TEXTFLAGS_DICT`（调研原话「`flags=<默认位>|TEXT_COLLECT_STRUCTURE`」）：那正是 0.88 s 那一行，白付 14 倍时间。为什么不用只有 `TEXT_COLLECT_STRUCTURE`：它关掉了空白与连字保留，标题文本要和页内文本可比（合并同名页、快照都靠它）。

2. **标题文本必须递归取**。结构块会嵌套：`H2 → Span → type0`。只取一层会拿到空串——实测 57 页课件第 5 页正是这个形状（第一层 `blocks` 里是 `type==2` 的 `Span`，没有 `lines`）。递归函数：

   ```python
   def _leaf_text(block) -> str:
       if block.get("type") == 2:
           return "".join(_leaf_text(child) for child in (block.get("blocks") or []))
       return "".join(span["text"] for line in (block.get("lines") or [])
                      for span in (line.get("spans") or []))
   ```

3. **角色映射只认 `std`，不认 `raw`**：`H1..H6 → 1..6`，`Title → 1`；`Sect` / `Part` / `Div` / `L` / `LI` / `LBody` / `Span` / `P` / `Textbox` / `Document` 不建节。为什么不用 `raw`：`raw` 是导出工具的私有名（同一个 `Sect` 的 raw 是 `Textbox`），跨文件不可比。为什么不用 `Sect`/`Part` 当层级：它们的语义是「版面块 / 分部」，不带级数，用它们当节只会把版面结构当章节。
4. **一页只认第一条标题**（按树顺序）。理由与 §2.1 同一件事：页是边界单位。记 `pdf_multi_heading_page` 日志以便将来观察（本语料 0 例）。
5. **只对有文本的页跑 dict**：先看 `page_texts[i]`（§2.8 接线时会先取一遍），空页跳过。否则一份 tagged 的扫描书会白跑整本 dict。
6. 三个坑写进注释与用例：`std` 可能是空串；`bbox` 可能是负数（实测 `3c8c6414` 第 7 页标题 `bbox.y0 = -1.9`，别拿 y 排序当「页首标题」）；块顺序是 MuPDF 的阅读顺序推断，不是逻辑顺序——所以只用它找标题，不用它拼正文。
7. **`TEXT_COLLECT_STRUCTURE` 没有官方成文说明**（调研 §3.1 已确认 readthedocs 查不到），所以快照回归是硬要求（§4.4）。不是「最好有」。

### 2.5 书签怎么读（`_toc_headings`）

```python
def _toc_headings(doc) -> list[tuple[int, str, int]]:
    """(level, title, page)；剥导出前缀、丢越界与超长条目。"""
```

- `doc.get_toc(simple=True)` → `[level, title, page]`，`level` 从 1 起。
- **剥导出前缀**：`^\s*(?:Slide|幻灯片)\s*\d+\s*[:：]\s*`。实测三份课件（57 / 127 / 37 页）的书签标题全是 `Slide N: <标题>`，`N` 与页码一致。为什么不是「一律砍到第一个冒号」：标题本身可能带冒号（`Chapter 2: Operating-System Structures`），按「关键字 + 数字 + 冒号」剥才不会吃掉正文。
- **校验并丢弃**：`1 ≤ page ≤ len(doc)`（指向站外或坏目标时 PyMuPDF 会给非页号）、剥完后非空、`2 ≤ len ≤ 80`。丢弃数量进诊断。
- **不重建层级**。本语料 57 条书签全是 level 1，`heading_path` 就是这条标题本身，一节平铺。任务是「要不要按 `3.1/3.2` 编号重建层级」，答案是**不要**：
  - 编号正则覆盖不到 `Chapter 7: Deadlocks`、`Operating System Structures` 这类无编号标题，会把这些页塞进错误的层级；
  - 错的层级没有任何闸门能发现（业界结论：Docling 的 `HeadingHierarchyOptions` 默认关闭，理由是「错的层级比没有层级更糟」）；
  - 有层级的书签（441 页教材那份：1/2/3 级共 245 条）**直接用 level**，那才是作者声明的层级，不需要我们猜。
- **同页多条**（441 页那份 47 页有 2–4 条）：该页归**最后一条**（最深、最具体的那条标题），其余条目不建节但参与层级栈。为什么是最后一条：`get_toc` 按文档顺序返回，同页最后一条是 `第1章 > 1.1 > 1.1.1` 里最细的那个，出题的 `chapter` 字段信息量最大；取第一条会把整页归给「第1章」。为什么不是「拼成一条路径」：一条 `heading_path` 只能表达一条路径，拼接会造出 `第1章 > 1.1 > 1.1.2` 这种文档里不存在的路径。
- 书签档在本语料几乎没有真实样本（§4.6），toc 档的测试要写成契约而不是取样。

### 2.6 组装节（`_build_sections`）

规则，按序：

1. 标题按 `(page, 出现顺序)` 排序。
2. **第一个标题之前的页 → 第 0 节，`heading_path=""`**。与 S1 的 `_sections`（`structure.py:111-141`）完全一致：封面、目录、习题页归「无标题节」，`section_idx=0`、`heading_path` 落库为 NULL（`base.py:137` 的 `or None`）。
3. 每个标题从它所在页开始，到下一个标题的前一页结束；最后一个标题延伸到最后一页。
4. **相邻两节的 `heading_path` 完全相同 → 合并成一节**，`pages` 接起来。实测：57 页课件 57 条标题 → 52 节（5 处合并），127 页 → 123 节，`3c8c6414` 42 条 → 41 节。
5. `index` 从 0 重排，`pages` 升序。

为什么合并同名相邻页：`phase0` §3.2 的结论是「一页 = 一个主题」，但同一标题连排两三页时它们是**同一个知识点被挤成几页**（`The Deadlock Problem` 在 `3c8c6414` 连占 3 页，`UNIX System Structure` 连占 2 页）。不合并的话 Q 线的「每节至少一题」会让同一个知识点吃掉 2–3 个配额。为什么不是「同名但不相邻也合并」：不相邻的同名节几乎都是「本章小结」这类横向重复，合并会造出不连续的节，`MIN(c.chunk_index)`（`quiz_generation_service.py:1465`）就失去意义。

### 2.7 切块（`PDFParser._split_pages_by_section`）

```python
def _split_pages_by_section(
    self, page_texts: Sequence[str], sections: Sequence[PdfSection]
) -> List[ParsedChunk]:
    """按节切：节内按页，页内按 _chunk_spans。块不跨节、不跨页。"""
    chunks: List[ParsedChunk] = []
    for section in sections:
        for page in section.pages:
            text = page_texts[page - 1] if page - 1 < len(page_texts) else ""
            for piece, level in self._chunk_spans(text):
                chunks.append(
                    ParsedChunk(
                        content=piece,
                        page_number=page,
                        chunk_index=len(chunks),
                        section_idx=section.index,
                        heading_path=section.heading_path or None,
                        metadata={"split_level": level},
                    )
                )
    return chunks
```

为什么不复用 `base._split_sections`（`parsers/base.py:119-141`）：它的签名是 `(sections, page_number)`，一个页码套全体块；PDF 一节跨多页，复用就是**每一块都写节的首块页码**。第二个原因见 §2.2（`.text` 鸭子类型）。

为什么把方法放在 `PDFParser` 而不是 `BaseParser`：`page_number` 在 PDF 上是必有、在 DOCX/Markdown 上是 NULL，把「按页」概念上提到基类，等于让三种格式替 PDF 的概念付费，并且会引诱 S1 的解析器去用它。

**节内超 400 字怎么办**：`_chunk_spans`（`base.py:143-174`）已经给出了答案，参数是 S1 定的 400/0/120 + 切点 snap 到 `。！？；`；一个 900 字的页会切成 3 块，同属一个 `section_idx`，这**今天就是这么切的**，S3 不改。为什么不是「一节拼起来再切」：见 §2.1。

**一节一页时怎么做**（本语料常态，5 份课件 1.1 页/节）：什么都不用做——整页正文进 `_chunk_spans`，`section_idx` 就是这一页的节号。块数 = 今天该页的块数。

### 2.8 接线（`PDFParser.parse`，`parsers/pdf_parser.py:57-114`）

现在的第 74–82 行是「逐页 `get_text()` → 立刻 `_split_text`」。改成「先收一遍 `page_texts` → 提取结构 → 按档位切」：

```python
page_texts = [doc[i].get_text() for i in range(len(doc))]      # 替换 74-82 的循环体
total_chars = sum(len(text.strip()) for text in page_texts)     # _log_if_scanned 需要
structure = extract_pdf_sections(doc, page_texts)               # 失败一律降级 none（§2.10）
if structure.source == SOURCE_NONE:
    all_chunks = [c for i, text in enumerate(page_texts, 1)
                  for c in self._split_text(text, page_number=i)]
else:
    all_chunks = self._split_pages_by_section(page_texts, structure.sections)
source = resolve_source(structure.source,
                        [c.heading_path for c in all_chunks], file=path.name)
```

四个细节：

1. `chunk_index` 仍然是 `len(chunks)` 累加、跨节不重置 —— 接口文档 §1.1 第 1 条的硬保证，`_split_text` 与 `_split_pages_by_section` 都是这个写法。
2. 顺序：节按页排、页内按文本序，所以 `chunk_index` 的递增顺序与今天完全一致。
3. `ParsedDocument`（`pdf_parser.py:99-111`）改三处：`structure_source=source`（现在写死 `SOURCE_NONE`，见 `pdf_parser.py:104`）、`chunker_version=PDF_CHUNKER_VERSION`、`metadata` 加 `"sections"`（与 `DocxParser` 的形状对齐，`docx_parser.py:71`）。
4. `logger.info("pdf_parsed", ...)`（`pdf_parser.py:89-97`）加 `sections`、`gate`；`structure_source` 现在传的是常量 `SOURCE_NONE`，改成真值。

### 2.9 版本与迁移

**本单不需要新迁移。** 逐列核对 `migrations/021_structured_chunking.py:64-70`：

| 列 | 021 的类型 | 本单要写的值 | 装得下 |
|---|---|---|---|
| `chunks.section_idx` | `integer` | 0..~250 | ✔ |
| `chunks.heading_path` | `text` | `"第3章 词法分析 > 3.1 ..."` 或 NULL | ✔ |
| `files.chunker_version` | `smallint NOT NULL DEFAULT 1` | 3 | ✔ |
| `files.structure_source` | `varchar(16)` | `tree` / `toc` / `none` | ✔ |

若评审最终要求加列（例如要存节数或诊断码），编号用 **024**（021=S1、022=Q1、023=S2），开单时锁号（`interface-chunks-to-quiz.md` §3）。

**`chunker_version` = 3（只给 PDF）**，常量 `PDF_CHUNKER_VERSION = 3` 放 `parsers/pdf_parser.py`，`ParsedDocument(chunker_version=3)`。

- 为什么不是「把 `base.CHUNKER_VERSION`（`base.py:13`）全局升到 3」：那一行会把 S1 已经按 2 切好的 DOCX/Markdown/TXT 行也标成新配方，S4 的待办集合（`chunker_version < N`）凭空多出一批不需要重切的文件，同时等于声称做过一次没发生的重切。
- 为什么不是「不动，PDF 继续写 2」：S4 要按版本号重算待办，S1 时代的 PDF（2、无节）与本单的 PDF（2、有节）必须能分开；否则要么全量重切（浪费），要么一份都不重切（新老混淆）。
- **代价要写进 S4 的施工单**：选片条件变成 `(doc_type='pdf' AND chunker_version<3) OR (doc_type<>'pdf' AND chunker_version<2)`。本单只写清，不实现。

**老文件不回填**：S1 时代的 PDF 行是 `chunker_version=2`、`section_idx NULL`、`structure_source='none'`，读侧看 `section_idx IS NULL` 就退回按页（`quiz_generation_service.py:1468` 的 `WHERE c.section_idx IS NOT NULL` 天然做到），行为与今天一致。

### 2.10 失败处理

`extract_pdf_sections` 整体包 try/except：任何异常（`get_toc()` 抛错、dict 解析抛错、坏 RoleMap）→ 记 `pdf_structure_failed`，返回 `PdfStructure("none", (), gate="failed")`，**上传照常成功**。这是 `plan-structure-chunking.md` §阶段 1 第 3 条（「结构读取失败被当成文件损坏」）在本单的落实——现在任何解析异常都会被 `parsers/ingestion.py:117-128` 包成 422「文件可能已损坏」。

单页级别也有 try/except：坏一页只丢那一页的标题（记 `pdf_structure_page_failed`），不整份降级。为什么分两级：整份降级会让一份好文件退回按页（结构全丢），单页降级只丢一个边界（`heading_path` 少一条，覆盖率闸门兜得住）。

### 2.11 代码落点（diff 视角）

| 文件 | 动作 | 位置 | 约行数 |
|---|---|---|---|
| `parsers/pdf_structure.py` | 新增：`extract_pdf_sections` / `_tree_headings` / `_toc_headings` / `_build_sections` / `_leaf_text` / `_repeated_heading` | 新文件 | ~200 |
| `parsers/pdf_parser.py` | 改 `parse`：先收 `page_texts`、提取结构、两条路径、`resolve_source`、日志与 `ParsedDocument` | 57-114（重点 74-111） | ~±30 |
| `parsers/pdf_parser.py` | 新增 `PDF_CHUNKER_VERSION = 3`、`_split_pages_by_section` | 文件头与 `_extract_images` 之前 | ~25 |
| `parsers/structure.py` | 加 `SOURCE_TREE = "tree"` / `SOURCE_TOC = "toc"`，docstring 的取值表加两行 | 50-52、25-35 | +6 |
| `tests/test_pdf_structure.py` | 新增单测（§4.1） | 新文件 | ~300 |
| `tests/test_pdf_structure_snapshot.py` | 快照回归（§4.4） | 新文件 | ~60 |
| `tests/fixtures/pdf-tagged-deck.pdf` | 新夹具（§4.2，待评审 R1） | 新二进制 | 516 KB |
| `tests/fixtures/pdf-structure-snapshot.json` | 快照（含 `pymupdf` 版本） | 新文件 | ~40 |
| `backend/scripts/evidence_s3_pdf.py` | 新增语料证据 | 新文件 | ~80 |
| `backend/scripts/evidence_s1_pdf.py` | 改断言：S1 的「语料全部 `structure_source=none`」已被 S3 取代 | 55、59-74 | ~10 |

不动的文件（明确写出来，防止顺手改）：`parsers/base.py`（参数与 `CHUNKER_VERSION` 都不动）、`parsers/ingestion.py`、`storage/models.py`、`storage/vector_store.py`、`services/*`、`migrations/*`、`docs/interface-chunks-to-quiz.md`（`tree`/`toc` 早在取值表里，本单是兑现而不是变更）。

---

## 2.12 【必修】页码只能来自 enumerate 下标，禁止用结构块的 number

评审实测：`691a521c` 的 31 个 `/H1` 结构块，`number` 属性几乎全是 `8`，**不是真实页码**（真实在页 7-40）。若实现方图省事用 `block["number"]` 当页码：

- `section_idx` 的页范围会静默错位
- 「块数 / content / page_number 逐块等于今天」这条核心承诺被击穿，而且**测试不会红**（看起来都合理）

**规定**：`_tree_headings` / `_toc_headings` 返回的 `page` 一律来自 `enumerate(doc)` 的页下标（+1），并在函数 docstring 里写明「禁止使用 StructureBlock.number」。

---

## 3. 与 Q 线的接口不变性检查

逐条对 `docs/interface-chunks-to-quiz.md` §1/§1.1：

| 约定 | 本设计怎么守 |
|---|---|
| 块不跨节（一个块只属于一个 `section_idx`） | 节由整页组成 + 块逐页切，构造上不可能跨 |
| 不造层级：拿不到就 `none` + NULL | 只有 `tree` / `toc` 两档，没有字号推断；两档都判负就 `none` |
| `chunk_index` 文件内单调、跨节不重置 | 两个路径都用 `len(chunks)` 累加（§2.8 第 1 点） |
| 同一文件不会一半有节、一半没有 | `source != none` 时节覆盖**全部页**（§2.2 不变量 1），所以每块都有 `section_idx`；`source == none` 时全 NULL |
| `section_idx` 非空但 `structure_source=none` 合法 | 闸门 4 触发时就是这一行（`resolve_source` 只降来源，不清 `heading_path`） |
| Q 线只看 `section_idx`，不看 `structure_source` | 本单不改 Q 线，且 `tree`/`toc`/`none` 三个值都能落进 `varchar(16)` |
| `page_number` 是源页号，不受切分方式影响 | 逐页切块，`page_number = 页号` |

---

## 4. 验收

### 4.1 新单测（`tests/test_pdf_structure.py`，`pytest.mark.unit`）

闸门与提取的接缝是 `extract_pdf_sections(doc, page_texts)` 与三个模块级私有函数；测试用 monkeypatch 换掉 `_tree_headings` / `_toc_headings` 来构造「只有树」「只有书签」「都有」「都没有」四种输入，**不依赖任何真实 PDF**（真实 PDF 只用在 §4.2 与 §4.5）。

| 用例 | 断言 |
|---|---|
| `test_sections_partition_all_pages` | `sorted(covered) == list(range(1, pages+1))`；节号 0..n-1 连续 |
| `test_front_matter_becomes_section_zero` | 首个标题在第 5 页 → 第 0 节 `pages=(1..4)`、`heading_path=""` |
| `test_adjacent_same_title_pages_merge` | 标题 A(p2) A(p3) B(p4) → 2 节，A 的 `pages=(2,3)` |
| `test_non_adjacent_same_title_does_not_merge` | A(p2) B(p3) A(p4) → 3 节 |
| `test_heading_path_stack` | H1(p1) H2(p2) H3(p3) H2(p4) → `第1章 > 1.2`，不残留 `1.1.1` |
| `test_toc_export_prefix_is_stripped` | `Slide 12: 词法分析` → `词法分析`；`Chapter 2: OS` 保持不变 |
| `test_toc_out_of_range_page_is_dropped` | `page=0` / `page=pages+1` 的条目被丢，且 `gate` 记数 |
| `test_toc_shared_page_keeps_last_entry` | 同页 3 条（1 级/2 级/3 级）→ 该页归属 3 级那条的路径 |
| `test_gate_min_headings_pdf` | 2 条标题 → `source == none`、`sections == ()` |
| `test_gate_long_heading_pdf` | 一条 81 字标题当正文；剩余标题 ≥3 则仍出结构 |
| `test_gate_repeated_heading_pdf` | 6 条里 4 条同名（≥60%）→ `source == none` |
| `test_tree_wins_over_toc` | 两个 finder 都给结果 → `source == "tree"` |
| `test_tree_skipped_when_not_tagged_and_no_toc` | `_tree_headings` 的 spy 不被调用（性能契约） |
| `test_structure_failure_falls_back_to_none` | finder 抛异常 → `source == none`、日志 `pdf_structure_failed`、不抛 |
| `test_page_level_failure_keeps_other_headings` | 第 3 页 dict 抛错 → 其余页标题仍在 |
| `test_repeated_heading_gate_matches_docx` | 同一组重复标题喂 DOCX 与 PDF 两条路径 → 两边都降为 `none`（钉住两份实现的等价性，§2.3） |

### 4.2 真实语料用例（`tests/test_parsers_formats.py` 追加）

夹具：`tests/fixtures/pdf-tagged-deck.pdf`（26 页那份 `75a72a83`，20 个 `/H1`，516 KB，待评审 R1）。理由：它是语料里**体积最小的带标题角色文件**；`insert_pdf` 抽页会把 `/StructTreeRoot` 和书签一起丢掉（实测：抽 8 页另存后 `MarkInfo {}`、`toc 0`、`StructTreeRoot null`），所以没有「截一份小夹具」这条路。

| 用例 | 断言 | 今天的状态 |
|---|---|---|
| `test_pdf_with_structure_labels_every_chunk` | `structure_source == "tree"`；17 节；26 块；每块 `section_idx is not None`；每块 `page_number` 属于该节的 `pages` | 红（今天恒 `none`） |
| `test_pdf_with_structure_keeps_chunk_contents` | `[c.content for c in chunks]` 与今天逐页 `_split_text` 的结果**逐块相等**；`page_number` 逐块相等 | 红（新路径不存在） |
| `test_pdf_tagged_without_heading_roles_is_none` | monkeypatch `_tree_headings → []` 且无书签 → `none`、`section_idx` 全 NULL、块与今天逐块相等 | 红（`gate` 字段不存在） |

### 4.3 真实语料（`backend/scripts/evidence_s3_pdf.py`，只读，30 份）

| # | 文件 | 断言 |
|---|---|---|
| a | `0da9788b`（57 页课件，书签 57 + 树 57） | `source=tree`；**52 节**；**63 块**（与今天相等）；`heading_path` 首段是 `编译原理与技术`；每块的页属于该节 |
| a' | `82c04c92`（127 页） | `source=tree`；123 节；146 块（与今天相等） |
| a'' | `d5e39008`（441 页扫描教材，书签 245、无树） | `source=toc`；**183 节**；23 块；第 107 页的块 `heading_path` 含 `4.2.3`；第 434–441 页的块落在 `封底` |
| b | `6c4b6fb6`(4 页) / `9942df26`(5 页) / `9fe61c8f`(3 页) / `9bdc5e8b`(6 页) / `a392aaa5`(1 页) / `ca4a3926`(4 页) | `source=none`；`section_idx` 全 NULL；块数与每块文本逐块等于今天 |
| b' | `691a521c`(42 页) | `source=tree`；**30 节**；第 1–6 页归第 0 节（`heading_path` NULL）；第 7 页起的块有路径 |
| c | 上面所有文件 | 块数、`content`、`page_number` 三项与今天逐块相等（「S3 不碰切点」的机器化表述） |

**关于任务书里的「全 `/P` 那份（`691a521c`）」**：这条要求在事实上不成立，验收必须换目标（详见 §5.2）。`691a521c` 全 42 页有 **31 个 `/H1`**（第 7–40 页，都是幻灯片标题），调研说它「只有 `/P`」是因为只看了前 3 页（1–6 页是习题页，确实没有标题角色）。真正「tagged 但无标题角色」的是上表 b 那 6 份。

### 4.4 结构树快照回归（`tests/test_pdf_structure_snapshot.py`）

夹具跑出两份东西，写进 `tests/fixtures/pdf-structure-snapshot.json`：

```json
{"pymupdf": "2.1", "file": "pdf-tagged-deck.pdf", "pages": 26,
 "headings": [[1, "Choose the best answer for the...", 1], [1, "Chapter 4: Threads(线程)", 8]],
 "sections": [[0, "Choose the best answer for the...", [1, 2, 3]]]}
```

断言两条：

1. 现跑结果与快照逐项相等；
2. `snapshot["pymupdf"] == fitz.__version__`，不等就失败，消息写清「升级 PyMuPDF 后跑 `backend/scripts/snapshot_pdf_structure.py` 重生成并人工 diff」。

为什么写版本号进快照：`TEXT_COLLECT_STRUCTURE` 官方无成文说明，而且**已经漂过一次**（§5.1）。版本号相等这一条把「静默漂移」变成「一次明确的失败」。

### 4.5 哪些是「改前红」

先写用例、再改代码（S1 立的规矩）。

**改前红**（新模块/新字段还不存在，现在跑必然失败）：§4.1 全部 16 条、§4.2 三条、§4.4 快照。

**今天就是绿的、本单必须继续绿**（它们是回归钉子，不是红用例）：§4.3 的 b/c 两组（无结构文件行为不变）、`test_parsers_formats.py:149-162` 的 `test_pdf_keeps_paging_and_has_no_structure`（夹具 `os-ch4-deadlock.pdf` 是 1 页未标记 PDF，S3 后仍 `none`，断言照旧绿）、`test_page_images.py:341/352` 的抽图用例。

**已经会红、必须在本单改掉的**：`backend/scripts/evidence_s1_pdf.py:55` 断言语料里「全部 `structure_source=none`」，S3 之后 30 条记录里有 19 条不是。它不在 pytest 里，但它是 S1 的验收证据，必须更新成「11 条才是 none（6 条 tagged 但无标题角色 + 5 条未标记）」，否则下一个人跑它就会以为 S3 把 S1 弄坏了。

### 4.6 一条测试设计上的提醒

书签档在本语料里**几乎没有真实样本**：30 条记录里 14 条有书签，其中 13 条同时有结构树（树先命中），唯一只有书签的是 441 页扫描教材（245 条书签、9 页有文本）。`phase0` 的 26 份快照给出的同一结论是 10 份有书签、9 份两者都有。所以 toc 档的行为只能靠 §4.1 的合成夹具钉住。写这些用例时要当契约写（层级、前缀、同页多条目、越界页号逐条断言），不能只断言「不报错」。

---

## 5. 风险

### 5.1 假章节边界（本单最大风险）

`TEXT_COLLECT_STRUCTURE` 没有官方说明，`to_chunks()` 这类 layout 驱动的路径会把项目符号当标题。实测 `to_chunks()` 在 57 页课件上产出 84 条 markdown 标题，其中 **26 条是 `#### ◼ 教学内容` / `## \uf06eExample` 这种项目符号**；`3c8c6414` 上它只认 28 条（真值是 42 条），`691a521c` 上把选择题选项（`A. resource allocator`）当成了章节名。这正是「假边界」，也正是本单拒绝它的原因。

本设计的两个来源都是**作者自己的声明**（tagged 角色 / 书签），不是猜。残余风险与处置：

| 形态 | 会不会发生 | 处置 |
|---|---|---|
| 页眉被标成 H1 每页重复 | 语料里没有（`Operating System Concepts` 是正文行，未标记） | 闸门 3 判 ≥60% 同名 → `none` |
| 项目符号被标成标题 | 语料里没有 | 闸门 2 下限 2 字挡掉 `◼`；若整页每行都是标题，闸门 1/3 挡不住 → 记录 `pdf_structure_dense`（节数 > 2×页数） |
| 一页 4 条书签导致节极碎 | 441 页教材（47 页如此），但无文本层 | 同页只认最深层那条（§2.5）；将来做文本型教材时改（R6） |
| 书签覆盖不到正文末尾 | 441 页教材：最后一条书签是「封底」(p433)，434–441 页全归它 | 接受：书签就是这么工作的；这 8 页是索引/附录，不是正文 |

### 5.2 `TEXT_COLLECT_STRUCTURE` 既无官方说明、又版本敏感（已经漂过一次）

调研（`pymupdf 1.28.2`，只看前 3 页）说 `691a521c` 没有任何标题角色；本机 2.1 全 42 页扫下来有 31 个 `/H1`。这是同一份文件、同一个 flag、不同版本/不同扫描范围给出的不同答案。

处置：`requirements.txt:41` 已经锁 `pymupdf>=2.1,<2.2`；快照记版本号并强制相等（§4.4）；升级 PyMuPDF 时必须重跑快照并人工看 diff。

### 5.3 性能

| 场景 | 实测 | 结论 |
|---|---|---|
| 结构提取（正确 flags，含逐页取文本） | 0.8–2.9 ms/页（57 页 0.10 s、127 页 0.37 s） | 占今天 `parse()`（0.44 / 1.16 s，含抽图）的 +22% / +32%，可接受 |
| 同一份用 `TEXTFLAGS_DICT` | 0.88 s / 91 页（14×） | 不用 |
| 未标记文件 | 0（先看 `MarkInfo`/`StructTreeRoot`） | 88 页未标记的那份不白跑 |
| `Document.to_chunks()` | 57 页 7.2 s；441 页 31.8 s（20–30×） | 不用（还有 §5.1 的准确率问题） |

### 5.4 其它

- **节边界精度 = 页边界**：文本型教材的「一页两节」认不出（§2.1）。
- **老文件读侧**：`section_idx NULL` 走按页，Q 线已有分支；S4 之前新老并存是预期的（§2.9）。
- **`parse_pages`（试卷路径，`pdf_parser.py:19-55`）不动**：试卷按页原文是产品语义，不建节。

---

## 6. 提交顺序

每步跑两套测试（后端 319 / 143，允许新增）。

| # | 内容 | 出口条件 |
|---|---|---|
| c1 | `parsers/pdf_structure.py` + `tests/test_pdf_structure.py`（无真实 PDF，全 monkeypatch） | 16 条单测绿；不碰任何现有文件 |
| c2 | 接线 `PDFParser.parse` + `_split_pages_by_section` + `PDF_CHUNKER_VERSION=3` + `structure.py` 两个常量 | §4.2 三条绿；无结构不变性用例绿 |
| c3 | 夹具 + 快照 + `backend/scripts/snapshot_pdf_structure.py` | 快照用例绿；含版本号 |
| c4 | `backend/scripts/evidence_s3_pdf.py` + 更新 `backend/scripts/evidence_s1_pdf.py:55` | 30 份语料表打印出来，§4.3 断言全绿 |
| c5 | 文档（本单 + `ROADMAP.md` 的 S3 行 + `STATUS.md`） | —— |

---

## 7. 待评审

| # | 待定事项 | 我的倾向与理由 |
|---|---|---|
| R1 | 要不要把 516 KB 的真实 tagged PDF 提交进 `tests/fixtures/` | 倾向提交一份。不提交就只能让树档测试依赖 `backend/uploads/` 并 skip，而 skip 掉的快照回归等于没有——`TEXT_COLLECT_STRUCTURE` 恰恰是最需要快照的那个 API |
| R2 | `chunker_version=3` 只给 PDF，还是全局升 3 | 只给 PDF。全局升会让 S4 重切一批没变的文件；写 3 的真理由不是「区分新老」（`section_idx IS NULL` 本身就能区分），而是**给 PDF 这个格式的切块配方一个独立版本号**，与 S1 的 2 语义对齐（§2.9） |
| R3 | 同名相邻页合并（52 节）还是严格一页一节（57 节） | 合并。`phase0` 的 1.1 页/节就是按合并算的；不合并会让同一知识点占掉 2–3 个出题配额（§2.6） |
| R4 | 同页多条书签取最后一条 | 取最后（最深）。取第一条会把整页归给「第1章」（§2.5） |
| R5 | `Slide N:` 之外还要不要剥别的前缀（`P12`、`第12页`、Keynote 的 `Slide N`） | 先只剥 `Slide|幻灯片 + 数字 + 冒号`。语料里只有这一种；加臆测的规则会吃掉真标题 |
| R6 | 文本型教材的「一页多节」什么时候做 | 本单不做。语料里唯一的多节文件是扫描件；等真的有一份文本型教材再开单（那时才需要按 bbox 把页内切开） |
| R7 | `PDF_CHUNKER_VERSION` 放 `pdf_parser.py` 还是 `base.py` | 放 `pdf_parser.py`。`base.py` 的 `CHUNKER_VERSION` 是「所有格式的默认配方」，PDF 的 3 是一个格式特例，混在一起会让「这个常量到底管谁」再次变糊 |
| R8 | `structure.py` 加两个常量（触碰 S1 的文件） | 加。取值词表只能有一个来源，否则迟早漂（§2.11） |
| R9 | 快照里强制 `pymupdf` 版本相等 | 强制。它是唯一能挡住静默漂移的机制（§4.4） |
| R10 | `TEXTFLAGS_DICT & ~TEXT_PRESERVE_IMAGES` 这个 flags 组合要不要写进某份文档 | 写进 `pdf_structure.py` 的模块 docstring。它是个 14 倍的时间差，不能只活在 commit message 里 |

---

## 附录 A：30 份语料实测（2026-11-27，`pymupdf 2.1`）

`节数` 是按本设计（含同名相邻页合并）跑出来的；`块数` 是今天的 `PDFParser().parse()` 实测（S3 后应当不变）。重复文件是同一份内容的不同上传记录（去重按 `(user, sha, category)`）。

| 文件（前缀） | 页 | 书签 | tagged | 树标题角色 | 档位 | 节数 | 块数（今天） | 每节页数 | 结构提取 |
|---|---|---|---|---|---|---|---|---|---|
| `0da9788b` | 57 | 57 | ✔ | 57 (H1×1, H2×56) | tree | 52 | 63 | 1.10 | 0.10 s |
| `82c04c92` | 127 | 127 | ✔ | 127 (H1×1, H2×126) | tree | 123 | 146 | 1.03 | 0.37 s |
| `badbc1f4` | 37 | 37 | ✔ | 37 (H1×1, H2×36) | tree | 37 | 38 | 1.00 | 0.05 s |
| `3c8c6414` | 67 | 0 | ✔ | 42 (H1×42) | tree | 41 | 70 | 1.63 | 0.06 s |
| `4812b805` | 60 | 0 | ✔ | 38 (H1×38) | tree | 38 | 61 | 1.58 | 0.05 s |
| `648472cd` | 91 | 0 | ✔ | 70 (H1×70) | tree | 61 | 107 | 1.49 | 0.10 s |
| `691a521c` | 42 | 0 | ✔ | **31 (H1×31)** | tree | 30 | 49 | 1.40 | 0.04 s |
| `75a72a83` | 26 | 0 | ✔ | 20 (H1×20) | tree | 17 | 26 | 1.53 | 0.02 s |
| `d5e39008` | 441 | 245 (1/2/3 级) | ✘ | 0 | toc | 183 | 23 | 2.41 | 0.01 s |
| `6c4b6fb6` | 4 | 0 | ✔ | 0（`P`/`TD`/`TH`） | none | — | 5 | — | 0 |
| `9942df26` | 5 | 0 | ✔ | 0（`P`/`TD`/`TH`） | none | — | 10 | — | 0 |
| `9fe61c8f` | 3 | 0 | ✔ | 0（`P`/`Part`/`TD`） | none | — | 5 | — | 0 |
| `9bdc5e8b` | 6 | 0 | ✔ | 0（`P`/`LI`/`Sect`） | none | — | 6 | — | 0 |
| `a392aaa5` | 1 | 0 | ✔ | 0（结构块 0 个） | none | — | 1 | — | 0 |
| `ca4a3926` | 4 | 0 | ✔ | 0（结构块 0 个） | none | — | 9 | — | 0 |
| `ea38d6e8` | 85 | 0 | ✘ | — | none | — | 88 | — | 0（跳过快路径） |
| `149fa780` | 88 | 0 | ✘ | — | none | — | 88 | — | 0 |
| `1a78f0ce` | 88 | 0 | ✘ | — | none | — | 92 | — | 0 |
| `344fda85` | 40 | 0 | ✘ | — | none | — | 47 | — | 0 |
| `814c831f` | 30 | 0 | ✘ | — | none | — | 32 | — | 0 |

（表里 20 行 = 20 份**独立文档**；`0da9788b` 这份内容在语料里有 9 条上传记录、`82c04c92` 有 4 条，合计 30 条记录。）

汇总：**18/30 条记录走 tree、1 条走 toc（441 页扫描教材，只有 9 页有文本层）、11 条落 none**。按独立文档数是 **8 份幻灯片走 tree + 1 份扫描教材走 toc + 11 份无结构**。无结构的 11 份里有 6 份是 1–6 页的试卷/习题页。

## 附录 B：`Document.to_chunks()` 实测（为什么不用）

| 文件 | 页 | `to_chunks()` 耗时 | 它给的 markdown 标题 | 其中项目符号 | 真值（书签/树） |
|---|---|---|---|---|---|
| `0da9788b` | 57 | 7.2 s | 84 | 26 | 57 |
| `3c8c6414` | 67 | 7.7 s | 28 | 6 | 42 |
| `691a521c` | 42 | 5.9 s | 32 | 1（另有选择题选项被当章节名） | 31 |
| `d5e39008` | 441 | 31.8 s | 0 | 0 | 245（扫描件，它抽出了别的文本） |

2.1 里它就是 `to_markdown()` 的包装，输出带 `#`/`##` 层级与 `**加粗**`（会把 `content` 变成 markdown，等于改每块文本），`ChunkMetadata` 里有 `section_id` / `section_path` 但没有「节→页区间」，且靠版面启发式猜标题。三条都撞上本单的底线（不改文本、不猜标题、要能过闸门），所以不用。

---

## 附录 C：实现注记（2026-11-27，落地后实测）

落地过程里发现施工单自身有 4 处需要订正，改的是数字与例子，不是决策：

1. **`d5e39008` 是 183 节，不是 245 节。** 245 是书签**条数**，而一页出现多条书签时该页只建一节（§2.5 的"该页归最后一条"），183 = 有书签的页数（47 页有 2–4 条）。§4.3 a'' 与附录 A 的数字已按实测订正，`backend/scripts/evidence_s3_pdf.py` 断言的是 183。245 条书签全部参与了 `heading_path` 的层级栈，所以第 107 页拿到的是 `第4章 语法分析 > 4.2 自顶向下分析方法 > 4.2.3 非递归预测分析`，这正是设计想要的结果。
2. **§4.2 的三条里有一条改造前就是绿的。** `test_pdf_with_structure_keeps_chunk_contents` 断言的是"新路径与今天逐块相等"，而今天的 `parse` 走的就是那条路径，所以它在改造前必然绿。真正红的是另外两条（`structure_source` 恒 `none`、`gate` 字段不存在），加上 §4.1 的 16 条与 §4.4 的快照。它仍然留着：S3 之后它才真正开始守"切点没动"。
3. **§4.1 的 `test_adjacent_same_title_pages_merge` 原例子会先撞上闸门 3。** `A(p2) A(p3) B(p4)` 是 2 条同名 / 3 条标题 = 67% ≥ 60%，整份会被判成页眉而降到 `none`，用例根本测不到合并。夹具因此多带两条不同标题（4 条标题里 2 条同名 = 50%）。真实语料标题几十条，不会碰到这个比例。
4. **有结构的 PDF 会拿到跨页单调的 `chunk_index`。** §2.7 的写法是 `len(chunks)` 累加，而 `_split_text` 是"页内从 0 起"的老写法（本单不动它），所以 `none` 路径与今天完全一致、结构路径的 `chunk_index` 变成跨页单调。核心承诺的三项（块数 / 每块 `content` / `page_number`）逐块相同，30 份语料 1845 块零差异；`chunk_index` 不在那三项里，且接口文档 §1.1 本来就要求"文件内单调"。

顺手落地的两件小事：`PdfStructure.headings` 记的是**过滤后**的标题条数（诊断用，不是页码），闸门 3 与 S1 的等价性由 `test_repeated_heading_gate_matches_docx` 钉住；`parse()` 的 `pdf_parsed` 日志与 `metadata` 都多了 `sections` 与 `gate`。