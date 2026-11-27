# P1 施工单：知识点升到笔记本级（v3）

> 2026-11-27。迁移 **026（加法）+ 027（删旧表，代码上线后才跑）**。
> **收尾状态（2026-11-27）**：两个脚本都已在共享库执行；027 连跑两次（第二次 `dropped=[]`），删前两张旧表各 0 行，旧 ORM 类同批从 `storage/models.py` 删除。本文其余部分保留当时的口径与推理。
> v3 修补 v2 的两个方向性错误：新行读者会静默归零、band 集合没落地；另补 GC 并发、部署顺序、指纹口径、0 块终态、aliases 并发。

---

## 0. 一句话

**知识点从"文件所有"改成"笔记本所有"；文件只是证据来源。**

---

## 1. 病灶（要改掉的）

| | 现状 | 后果 |
|---|---|---|
| 知识点归属 | `file_knowledge_points(file_id, ...)` | 两份课件同一概念 → 两条，互不相认 |
| 出题 | 按文件出 | 无法跨文件覆盖 |
| 提炼状态 | `file_knowledge_extractions(file_id)` | 同一文件在两本笔记本里会串 |

---

## 2. 数据模型

### 2.1 新表 `notebook_knowledge_points`

```
id          uuid PK
notebook_id uuid NOT NULL → notebooks(id) ON DELETE CASCADE
point_key   varchar(200) NOT NULL   -- 复用现有 _point_key
name        varchar(200) NOT NULL
aliases     jsonb NOT NULL DEFAULT '[]'
created_at  timestamptz NOT NULL
UNIQUE (notebook_id, point_key)
```

### 2.2 新表 `knowledge_point_evidence`（P1 只有课件证据）

```
id         uuid PK
point_id   uuid NOT NULL → notebook_knowledge_points(id) ON DELETE CASCADE
chunk_id   uuid NOT NULL → chunks(id) ON DELETE CASCADE
created_at timestamptz NOT NULL
UNIQUE (point_id, chunk_id)
INDEX (chunk_id)     -- 换证据时按 chunk_id 删，外键列不自动建索引
```

P1 不建 `exam_question_id`（`exam_questions` 表 P2 才建）。P2 再加列 + FK + 二选一约束。

### 2.3 `file_knowledge_extractions` → `notebook_knowledge_extractions`

```
PRIMARY KEY (notebook_id, file_id)
status             varchar(16)   -- ok / empty / no_text_layer / failed / gave_up
batch_total        smallint
batch_done         smallint
truncated          boolean
retry_count        smallint
chunks_fingerprint varchar(80)   -- 见 §2.6
extracted_at       timestamptz
error_message      text
```

### 2.4 `quiz_set_knowledge_points`：**双写（不是只加 point_id）**

```
新增：point_id  uuid NULL → notebook_knowledge_points(id)
保留并继续填：file_id / section_idx / page / chapter / point
```

**v3 的关键改动**：新行**同时**填 `point_id` 和从"主证据"推导出来的老列。

理由（v2 的方向性错误）：v2 写"新行只填 point_id、老列留 NULL，读侧回退老列"。但新行的老列是 NULL，回退读到的还是 NULL：

- `_weak_sections` 的 `WHERE kp.section_idx IS NOT NULL` 会把**所有新行滤掉** → 薄弱节统计静默归零
- `_section_usage` 按 `(file_id, section_idx, page)` 分组 → 所有新行落到垃圾键，真实节全被当成"没出过题"

**双写规则（v4 修两处）**：

```
写入时，对每个 (点, 文件) 组合各落一行，取该文件内的主证据（MIN(chunk_index)）：
  file_id     = 块.file_id
  section_idx = 块.section_idx        （可空）
  page        = 块.page_number        （可空）
  chapter     = 块.heading_path or '未标注'   ← v4 必改
  point       = 点的 name
→ 老列全部有值，所有现有读者**一行不改**
```

**为什么必须"每个 (点, 文件) 一行"**（v4 修）：一个概念可能同时出现在两份课件里。若按"每个点只落一行"，那个点只会挂到 `MIN(chunk_index)` 所在的文件与那一节，另一个文件的节会被 `_prepare_from_units` 的 `missing` 误判为"没提炼过"，进而重复提炼/退回抽样。现有 `_seed_file_points` 本来就是按文件循环再写，粒度已经是 per-file，施工单只是没写清。

**`chapter` 必须兜底**（v4 必改）：`quiz_set_knowledge_points.chapter` 是 `NOT NULL DEFAULT '未标注'`，而无结构 PDF 的 `heading_path` 是 NULL，照字面写会 NOT NULL 违约。现有 `_normalize_points` 就是这么兜的。

**代价写明**：冗余列在"点的证据变化后"可能过期。可接受——下一单（P1.5）再收敛成纯推导。这样本单的改动面从"改 6 个读者"缩回"改 1 处写入"。

### 2.5 `_point_band` 不动（v3）

v2 说"一个点属于它全部证据所在的节集合"，但 `_point_band` 返回的是单键，`have` / `missing` / `by_band` 都按单键工作。改成集合会：

- `tuple not in set[frozenset]` 恒真 → **每节每轮都重提炼**
- `by_band` 查不到 → shortfall / 0 题

**v3 决定：`_point_band` 保持单键**，由 §2.4 的双写保证它拿得到 `(file_id, section_idx)`。跨文件同一概念会产生两条 band，这是**期望行为**（两个文件各出一题都合理）。

### 2.6 `chunks_fingerprint` 口径（写死，禁止两处各算）

```
fingerprint = f"{chunker_version}:{n}:{max_idx}"
  其中 n       = count(*) from chunks
                 where file_id=:f and regexp_replace(content, '^\s+|\s+$', '', 'g') <> ''
       max_idx = coalesce(max(chunk_index), -1) 同上过滤
       chunker_version 取 files.chunker_version
```

**同一个函数** `_chunk_fingerprint(session, file_id)` 供写侧与读侧共用。任何一侧自己写 SQL 都会造成"每读必重提"。

**"有文字"的判据也要统一**（v4 补）：提炼侧 `_load_chunks` 用 Python `.strip()`（去掉 `\n\t`），而 `btrim()` 只去空格。两侧判据不同会产生"全空白块算不算有文字"的分歧。统一用 `regexp_replace(content, '^\s+|\s+$', '', 'g') <> ''`，与 Python `strip()` 语义一致。

**已知局限**：不含内容哈希。内容变但块数/最大块号不变时判"一致"。但本系统文件按 sha256 去重、内容不可变，改内容等于换 `file_id`；唯一漏判是"S4 同版本重切且块数恰好不变"，概率低且 S4 会重置状态。写进注释。

---

## 3. 流程

### 3.1 入口

```
ensure_file_points(file_id, notebook_id, *, deadline_at) -> (status, point_ids)
```

沿用现有并行 gather（不改逐个）。

### 3.2 幂等与 GC（v3 加串行化）

```
① 事务外：读块、分批、逐批调模型 → [{point_name, chunk_id}]
② 单事务内：
     pg_advisory_xact_lock(hashtext(notebook_id))        ← v3 新增
     DELETE 证据 WHERE chunk_id IN (该文件的块)
     UPSERT 点（v4 重写，别名来源是"本次进入的 name"）：
        INSERT INTO notebook_knowledge_points (..., aliases) VALUES (..., '[]')
        ON CONFLICT (notebook_id, point_key) DO UPDATE SET aliases = CASE
          WHEN notebook_knowledge_points.name = EXCLUDED.name
            THEN notebook_knowledge_points.aliases
          ELSE notebook_knowledge_points.aliases || jsonb_build_array(EXCLUDED.name)
        END
     INSERT 证据 ON CONFLICT DO NOTHING
     GC：DELETE 点 WHERE notebook_id=:n AND NOT EXISTS (证据)
     UPDATE 状态行（status / 进度 / fingerprint）
```

**为什么加 advisory lock**：`_store` 在全局信号量**之外**（信号量只包住模型调用），同笔记本两文件可并发写+GC。GC 在 READ COMMITTED 下看不到另一个事务未提交的证据 → **共享点可能被误删**。按笔记本加事务级 advisory lock，串行化这一段（只锁写库那几毫秒，不锁模型调用）。

**aliases 三件事**（v4 定）：

1. 必须 `ON CONFLICT DO UPDATE`（`DO NOTHING` 后再 append 是跨语句读改写，并发丢更新）
2. **INSERT 侧传 `'[]'`，不能传 NULL**（`jsonb || NULL` 返回 NULL，撞 NOT NULL）
3. **拼的是"本次进入的 name"，且仅当它 ≠ 已有 name 时**——否则同一写法在两份课件各出现一次（最常见的合并场景）会被记成假别名

### 3.3 出题读点（三条路径）

```
① 对选中文件逐个 ensure_file_points
② 汇总这些文件贡献的点
③ 按节配额：band 用双写的老列（§2.5）
④ 复制进套卡：point_id + 从主证据推导的老列（§2.4）
```

保留的现有行为：五重勾选校验、免勾选取全部、按节等距、每节 ≤2 题、每点 ≤2 题、拿不到点退回抽样。

### 3.4 读侧判定顺序（v3 重排：指纹优先于终态）

```
① 算当前指纹 fp_now
② 状态行存在且 fingerprint == fp_now
     → 按 status 短路：ok 用缓存；empty/failed 看 retry_count；no_text_layer/gave_up 返回 None
③ 指纹不一致（含 fingerprint 为 NULL 的老行）→ **一律重提**，不看 status
④ 无状态行 → 重提
```

**为什么把指纹放在终态前面**（v3 修）：否则 S4 删块后 status 仍是 `no_text_layer`（0 块被写成"无文字"），之后补回块也**永久不再提炼**。指纹变化即视为"文件变了"，终态作废。

**0 块 ≠ 无文字层**：0 块时按指纹判定；若指纹与记录一致（确实一直是 0 块），才写 `no_text_layer` 终态。

---

## 4. 接口

`GET …/files/{file_id}/knowledge-points`

- 语义：这份文件贡献了哪些点
- 字段：`point` / `chapter` / `page` / `shared`（是否也被本笔记本其他文件贡献）
- 老行（`point_id IS NULL`）照旧读老列

---

## 5. 迁移与部署顺序（v3 拆成两个）

### 5.1 `026_notebook_knowledge_points.py`（加法，可重复执行）

1. 建两张新表 + `notebook_knowledge_extractions`
2. 从旧状态表按"文件所属笔记本"展开复制；**`chunks_fingerprint` 用当前块现算回填**（不留 NULL）
3. 数据搬运（点与证据**同事务成对建**）：
   - 旧行 → 该文件的每个所属笔记本
   - UPSERT 点（合并时 append alias）
   - 找回块：`(file_id, section_idx, page)` 可能命中多块 → **取 `MIN(chunk_index)`**；找不到 → **整行不建**，计数记日志
4. `quiz_set_knowledge_points` 加 `point_id`，回填（按 `set_id` + 归一化名字）；匹配不上留 NULL
5. **不 DROP 任何表**
6. 全部 `to_regclass` 守卫；新库（`create_all`）跳过 2–4

**备份**：`backend/.backups/026/`（gitignore），导出两张旧表 JSON。

**对账**：搬运前行数 / 新点数 / 证据行数 / 跳过行数。

### 5.2 `027_drop_file_knowledge_tables.py`（代码上线后再跑）

`DROP TABLE IF EXISTS file_knowledge_points`、`DROP TABLE IF EXISTS file_knowledge_extractions`（新库上旧表本就不存在，不加 `IF EXISTS` 会报错）。

### 5.3 部署顺序（必须写进部署说明）

```
① 跑 026（此时老代码仍可工作：旧表还在，只是多了新表）
② 上线新代码（读写新表）
③ 观察一天
④ 跑 027 删旧表
```

**反过来会 500**：025 的惯例是"先迁移再起代码"，但那是纯加法；026 若在同一脚本里 DROP，迁移完成到代码上线之间的老代码会 `UndefinedTable`。

---

## 6. 验收

| # | 用例 | 断言 |
|---|---|---|
| 1 | 两份课件含同一概念 | 笔记本 1 条点、证据 2 条、`aliases` 有记录 |
| 2 | 勾两份课件出题 | `quizzes.source_chunk_ids` **跨两个文件的块**（不是看 `source_file_ids`） |
| 3 | 同一文件在两本笔记本 | 各一份点；状态表两行 |
| 4 | 重跑提炼 | 点集/证据集不变；无孤儿点 |
| 5 | **共享点 GC** | A、B 共享 → A 重提后不含它、B 仍含 → 点活着 |
| 6 | **S4 重提** | 删块后重新出现新块 → 该文件的点会被重新提炼出来（哪怕 status 曾是 `no_text_layer`） |
| 7 | 0 块 | 指纹一致才写 `no_text_layer`；之后补回块能重提 |
| 8 | **新行薄弱节** | 迁移后新建套卡、重做错一道 → 再建一套时**该节在计划里被优先**（行为，不看内部函数） |
| 9 | 老行详情 | `point_id IS NULL` 的套卡，章节/页码仍显示 |
| 10 | 新库 | 空库 `create_all` + 026 后，**能正常上传一份课件并出题**（端到端跑通，不看 schema 形状） |
| 11 | 迁移后可用性 | 迁移完成后，**老套卡详情页仍能看到章节与页码**、**新出题能跨文件取材**（行为，不看对账数字） |
| 12 | aliases 并发 | 两文件同时提炼同名点 → aliases 含两种写法，不丢 |
| 13 | 不回归 | 现有两条真链路用例（按节出题 A6、试卷按页 E1/E2）**行为不变**；全量测试全绿 |

---

## 7. 风险与裁决

### 7.1 React/ReAct：接受合并 + 留痕

- 接受：笔记本内归一化同名 = 同一概念（提炼时没有可靠消歧维度）
- 留痕：`aliases` 记被合并写法（React + ReAct 合并时 `name="React"`、`aliases=["ReAct"]`，共 2 个名字，不是"两条 aliases"）；`knowledge_point_merged` 日志记来源文件
- 重写 `test_file_points_service.py:513`（它钉的是"跨节不合并"）

### 7.2 其它风险

| 风险 | 处置 |
|---|---|
| GC 误删共享点 | notebook 级 advisory lock（§3.2） |
| 孤儿点留存 | 删文件 → 证据级联删 → 点无证据但**留在库里**。它不会出现在任何接口（唯一的接口是"某文件贡献了哪些点"，按证据 join），下次提炼时 GC 自愈，同 key 再出现会复用。**明文接受，不额外处理** |
| 指纹两处口径不一致 | 单一 `_chunk_fingerprint()`（§2.6） |
| 迁移丢数据 | 备份 + 回滚脚本（旧 DDL 逐列复刻，含 `section_key` 生成列） |
| 冗余列过期 | 记入 P1.5 待办 |
| 详情接口变慢 | 双写让详情仍读老列，不变慢 |

---

## 8. 提交顺序

| 提交 | 内容 |
|---|---|
| c1 | 026 迁移（两表 + 状态表 + 搬运 + 回填指纹），含备份与对账 |
| c2 | 服务层：`_point_key` 复用、事务外提炼、advisory lock、`ON CONFLICT DO UPDATE` aliases、`_chunk_fingerprint` |
| c3 | 读侧：指纹优先判定；0 块处理；双写进套卡；出题三路径 |
| c4 | 接口贡献视图 + `shared` |
| c5 | 重写 `test_same_name_in_two_sections_keeps_both`；补 13 条验收 |
| c6 | 027 删旧表脚本（不立即执行） |

---

## 9. 不做

- 试卷题库与试卷标点（P2）
- 问答按勾选资料限定（P3）
- 判分改序号（P4）
- 去掉套卡知识点冗余列（P1.5）
