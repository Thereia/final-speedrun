# S1 施工单：结构化切分（DOCX / Markdown / TXT）

> 2026-11-26。上游：`docs/research/research-structure-chunking.md`、`docs/research/research-pdf-industry-practice.md`、`docs/probe/phase0-corpus-structure.md`。
> PDF 的结构提取是 S3，本单不碰 PDF 的切块逻辑（只统一参数）。

---

## 1. 目标

**DOCX / Markdown 按标题切块，TXT 明确"没有结构"；三种格式都能上传、入库、检索。**

为什么先做这三种：DOCX 现在把全文压成一段再按 800 字硬切（标题全丢），是现状最差的一档；Markdown 的标题层级是格式自带的，零推断；TXT 没有结构但要能进来（不能因为没结构就拒收）。

---

## 2. 迁移 021（纯加法，可重复执行）

`chunks` 加两列：

| 列 | 类型 | 语义 |
|---|---|---|
| `section_idx` | INTEGER NULL | 这一块属于文件的第几节（0 起，按文档顺序） |
| `heading_path` | TEXT NULL | 这一节在文档里的路径，例如 `第3章 词法分析 > 3.1 词法分析程序` |

`files`（或对应文件表）加两列：

| 列 | 语义 |
|---|---|
| `chunker_version` | SMALLINT NOT NULL DEFAULT 1，老数据天然是 1，新切法写 2 |
| `structure_source` | VARCHAR(16) NULL：`heading` / `outline` / `none` |

**不回填**：老数据的 `section_idx` / `heading_path` 保持 NULL，读侧当作"没有节"。老文件重切是 S3 之后的事。

---

## 3. 结构提取规则

### DOCX
读段落的大纲级别（`w:outlineLvl`），**不要用样式名**（中文 Word 的样式名可能是"标题 1"，不可靠）。级别 0–8 对应 1–9 级标题；`TOC Heading`（值 9）不算标题。
判定不出来的文档 → `structure_source = none`，退回按长度切。

### Markdown
`#` 的个数即层级。**代码围栏（```）里的 `#` 不是标题**，必须跳过。标题行本身不进正文块（只进 `heading_path`）。

### TXT
没有结构。`structure_source = none`，直接按长度切。

### 三档共用的闸门（防止"看起来成功其实是垃圾"）
1. 标题数 ≥ 3，否则整份按 `none` 处理
2. 单条标题文本 ≤ 80 字（超长的多半是正文被误标）
3. 同一标题文本出现在 ≥ 60% 的节上 → 判为页眉/课程名，整份降级 `none`
4. 最终覆盖率（有 `heading_path` 的块占比）< 0.5 → 记一条 `structure_low_coverage` 日志，`structure_source` 写 `none`，**但已抽到的 heading_path 不清空**

---

## 4. 切块规则

| 参数 | 现值 | 改成 | 理由 |
|---|---|---|---|
| 块上限 | 800 字 | **400 字** | 中文 1 字≈1 token；Chroma 实测 400 比 800 好 |
| 最小块 | 300 字 | **120 字** | 300 会把一个 200 字的节硬切碎 |
| 重叠 | 100 字 | **0** | 结构优先时重叠会污染节边界；只在"单段超 400 字被硬切"时保留 50 字重叠 |
| 切点 | 任意 | **snap 到 `。？！；` 或段末** | 0 重叠下切在句中等于必然假拒答 |

**节内切**：一节正文先整体成段，超过 400 字再按段落递归切。
**块不跨节**：一个块只属于一个 `section_idx`。
**PDF 本单只改参数**（400/120/0 + snap），切块仍按页；它的结构提取在 S3。

---

## 5. 上传与类型

- 新支持：`.md` / `.markdown` / `.txt`
- 后端解析注册表加三项；上传白名单与错误文案同步
- 前端文件选择框的 `accept` 加上这三个后缀
- 分类映射：这三种归 `material`（和课件同类），不是 `exam`
- **扫描件检测**：PDF 每页平均字符数 < 20 时，`structure_source = none` 并记一条 `file_looks_scanned` 日志（本单只记日志，不改上传行为）

---

## 6. 验收

| 用例 | 断言 |
|---|---|
| DOCX 真实夹具 | `os-ch3-scheduling.docx`（Heading1×1 + Heading2×7）→ 切出 ≥ 8 节，`heading_path` 非空，块不跨节 |
| DOCX 无标题 | 一份纯段落 docx → `structure_source=none`，块与今天行为一致（除参数变化） |
| Markdown | 含 `#`/`##`/代码围栏的 md → 代码里的 `#` 不被当标题，层级正确 |
| TXT | 一份 txt → `none`，按 400 字切，不报错 |
| 上传 | 三种后缀都能上传、入库、被检索命中 |
| 无结构 PDF | 现有 26 份里那份全 `/P` 的 → `structure_source=none`，行为不变（除参数） |
| 结构 PDF | 暂不验（S3 才做），但要保证它今天仍按页切、不报错 |
| 参数 | 所有块的字符数 ≤ 400（除单个不可切分的超长段），切点都落在标点或段末 |
| 两套测试 | 319 / 143 全绿（允许新增用例） |

---

## 7. 边界

- **不做** PDF 的结构提取（S3）、不做抽图（S2）、不做老数据重切、不动出题服务、不动检索排序、不动前端展示逻辑（除 `accept` 属性）
- 不新增依赖
- 不碰 R1.5 / R3 的范围（`llm/`、`agent/`、`tools/`、`preferences/`、题目相关表）

---

## 8. 提交顺序

1. c1 迁移 021 + 模型加列
2. c2 `structure.py`（DOCX/MD 提取器 + 三档闸门）+ 单测
3. c3 两个新解析器（md/txt）+ 上传白名单
4. c4 切块参数与 snap 修正（PDF/DOCX/MD/TXT 共用）
5. c5 验收补齐（真实夹具、代码围栏、扫描件日志）

每步跑两套测试。
