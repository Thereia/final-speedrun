# 接口约定：切分（S 线）与出题（Q 线）之间

> 2026-11-26。两条线并行开发的前提。**改字段语义必须先改这份文件，再动代码。**

---

## 1. S 线产出什么

入库时写入，出题时只读：

| 字段 | 语义 | 可为空 | 谁保证 |
|---|---|---|---|
| `chunks.section_idx` | 这一块属于文件的第几节（0 起，按文档顺序） | 是（NULL = 没有结构） | S1 已落地；S3 让 PDF 也有值 |
| `chunks.heading_path` | 这一节的路径，如 `第3章 词法分析 > 3.1 词法分析程序` | 是 | 同上 |
| `chunks.page_number` | 源页号（PDF 有，DOCX/MD/TXT 为空） | 是 | 始终保留，不受切分方式影响 |
| `files.structure_source` | 结构从哪来：`outline` / `heading` / `tree` / `toc` / `none` | 是 | S 线 |

**两条硬保证**：

1. **块不跨节**：一个块只属于一个 `section_idx`
2. **不造层级**：拿不到结构就写 `none` + NULL，不靠字号猜

## 1.1 三个容易踩的细节（Q1 设计时提出的，已核实）

| 细节 | 事实 |
|---|---|
| `chunk_index` 是否在文件内单调 | **是**。`_split_sections` 用 `len(chunks)` 累加，跨节不重置；PDF 的 `parse` 同样用 `len(chunks)` |
| 同一文件会不会「一半块有节、一半没有」 | **不会**。同一份文件只走一条路径：`_split_sections`（全部有 `section_idx`）或 `_split_text`（全部 NULL）。S4 重切也必须守住这条 |
| `section_idx` 非空但 `structure_source = none` 是什么情况 | **可能且合法**：覆盖率闸门只降来源、不清已经抽到的节。**Q 线判据只看 `section_idx` 是否为空，不看 `structure_source`**——后者只用于诊断与展示 |

## 2. Q 线怎么用

```
free_slots / 知识点分配：
    SELECT section_idx, heading_path, count(*) FROM chunks
     WHERE file_id = ANY(:files) AND section_idx IS NOT NULL
     GROUP BY 1,2
  → 有行：按节分配（每节至少一题，长节可多题）
  → 无行：退回按页/分层抽样（现状）

chapter 字段：
    有 heading_path → 直接填它
    没有           → 填「未标注」（不再让模型猜）
```

**Q 线不许做的事**：不读 `chunker_version`、不判断文件类型、不重算节边界。

## 3. 并行的边界

| 线 | 只改这些 | 不碰 |
|---|---|---|
| S | `parsers/`、`parsers/ingestion.py`、`file_service`、`models` 的 `Chunk`/`DocumentFile`、`migrations/`、资料相关前端 | 出题服务、题目表、题库接口 |
| Q | `services/quiz_generation_service.py`、`services/quiz_set_service.py` 的选题部分、出题 prompt、`api/quiz_sets.py` | `parsers/`、`ingestion.py`、`Chunk`/`DocumentFile` |

共享文件只有 `storage/models.py`（各改各的类）与文档；迁移编号先到先得，**开单时锁号**。

## 4. 变更流程

1. 谁要改上面三个字段的语义 → 先提 PR 改本文件
2. 另一条线确认「我的读法还成立」或同步改读法
3. 各自合入

违反这条会怎样：一侧悄悄把 `section_idx` 从「文件内序号」改成「全局序号」，另一侧按节分组会静默出错，而且没有测试能发现——因为两边各自的用例都还是绿的。
