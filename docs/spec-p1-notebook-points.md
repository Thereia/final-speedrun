# P1 施工单：知识点升到笔记本级（v2，按 GLM 评审重写）

> 2026-11-27。迁移编号 **026**。
> v2 相对 v1 的改动集中在五处：证据表外键、幂等顺序、读者清单、重提链路、验收对象。

---

## 0. 一句话

**知识点从"文件所有"改成"笔记本所有"；文件只是证据来源。**

---

## 1. 现状与病灶

| | 现状 | 后果 |
|---|---|---|
| 知识点归属 | `file_knowledge_points(file_id, ...)` | 两份课件讲同一概念 → 两条，互不相认 |
| 出题 | 按文件出，勾 3 份就是 3 套独立的点 | 无法跨文件覆盖 |
| 试卷 | 不落点 | 两边无法对齐（P2 才处理） |
| 提炼状态 | `file_knowledge_extractions(file_id)` | 同一文件在两本笔记本里会串 |

---

## 2. 数据模型

### 2.1 新表 `notebook_knowledge_points`

```
id            uuid PK
notebook_id   uuid NOT NULL → notebooks(id) ON DELETE CASCADE
point_key     varchar(200) NOT NULL   -- 归一化名（复用现有 _point_key）
name          varchar(200) NOT NULL   -- 首次出现的原始写法
aliases       jsonb NOT NULL DEFAULT '[]'  -- 被合并进来的其他写法
created_at    timestamptz NOT NULL
UNIQUE (notebook_id, point_key)
INDEX (notebook_id)
```

**`aliases` 是 v2 新增**：合并时把其他写法记进去（`["ReAct", "ReAct 范式"]`），界面上可以显示"也叫……"。

### 2.2 新表 `knowledge_point_evidence`（P1 只存课件证据）

```
id          uuid PK
point_id    uuid NOT NULL → notebook_knowledge_points(id) ON DELETE CASCADE
chunk_id    uuid NOT NULL → chunks(id) ON DELETE CASCADE
created_at  timestamptz NOT NULL
UNIQUE (point_id, chunk_id)
INDEX (chunk_id)          -- §3.2 按 chunk_id 删证据要走它；PG 外键列不自动建索引
```

**v2 的关键改动：P1 不建 `exam_question_id`。**

原因：`exam_questions` 表要 P2 才建，现在写外键迁移直接报 `relation does not exist`。P2 再加列、加 FK、加 `CHECK (chunk_id IS NOT NULL) <> (exam_question_id IS NOT NULL)`。

P1 期间"一条证据恰好指向一个块"由 `chunk_id NOT NULL` 保证。

### 2.3 改造 `file_knowledge_extractions` → `notebook_knowledge_extractions`

```
PRIMARY KEY (notebook_id, file_id)
status           varchar(16)   -- ok / empty / no_text_layer / failed / gave_up
batch_total      smallint
batch_done       smallint
truncated        boolean
retry_count      smallint
chunks_fingerprint varchar(80)  -- v2 新增：提炼时的块快照，见 §3.4
extracted_at     timestamptz
error_message    text
```

**`chunks_fingerprint` 为什么必须有**：v1 说"用 `files.chunker_version` 比对"，但**没有记下提炼时的版本**就没有另一边可比。fingerprint = `chunker_version + 块数 + 最大 chunk_index` 的短哈希；读侧发现与当前块不一致 → 判定"块被重切过"，重提。这直接修掉 S4 之后"永久不再提炼"的死路。

### 2.4 `quiz_set_knowledge_points` 瘦身（只加不删）

```
新增：point_id uuid NULL → notebook_knowledge_points(id)
保留：file_id / page / section_idx / chapter / point（老列，本单不删）
```

**双写期规则（必须写进代码注释）**：

- 新写入：只填 `point_id`，老列留 NULL
- 老行：`point_id IS NULL`，读侧**回退读老列**
- `quizzes.knowledge_point_id` 外键不动

**读者清单（v2 新增，逐条要改）**：

| 读者 | 位置 | 改法 |
|---|---|---|
| `_load_points` | `quiz_generation_service.py`（出题计划读点） | 读 `point_id`，JOIN 证据取节 |
| `_section_usage` | 同上，按节统计已用 | `point_id` 为空时回退老 `section_idx` |
| `_weak_sections` | 同上，薄弱节聚合 | 同上；**不回退会让薄弱节统计静默归零** |
| `_knowledge_points` | `quiz_set_service.py`，详情接口 | 从证据推导 chapter/page，为空回退老列 |
| `scripts/q1_acceptance_a6.py` | 验收脚本 | 同步 |
| `test_quiz_q1_acceptance.py` | 两处断言 | 同步 |

---

## 3. 提炼流程

### 3.1 入口签名

```
ensure_file_points(file_id, notebook_id, *, deadline_at) -> (status, point_ids)
```

**沿用现有并行 gather**（不改成"逐个"）。

### 3.2 幂等（v2 重写：提炼在事务外）

```
① 事务外：读块、分批、逐批调模型 → 得到 [{point_name, chunk_id}]
   （每批数十秒，绝不能持锁跨事务）
② 单个事务内原子完成：
     DELETE FROM knowledge_point_evidence
       WHERE chunk_id IN (SELECT id FROM chunks WHERE file_id=:f)
     UPSERT 点（ON CONFLICT (notebook_id, point_key) DO NOTHING；
                 已存在时把新写法 append 进 aliases）
     INSERT 证据（ON CONFLICT DO NOTHING）
     GC：DELETE 点 WHERE notebook_id=:n AND id NOT IN (SELECT point_id FROM evidence)
     UPDATE 状态行（status / 进度 / fingerprint）
```

**为什么必须这样**（GLM 指出的丢点窗口）：

```
v1 写法 = 单事务里"先删证据 → 再调模型"
  ├─ 真单事务：模型调用期间持锁数十秒（现有代码明确拆掉的坑）
  └─ 拆开事务：DELETE 先提交 → 提炼超时 → 这份文件的证据全没了
                → 下一次别的文件成功跑，GC 就把这个点删掉
                → 一次瞬时失败 = 永久丢点
```

### 3.3 出题取节（v2 改：点属于它**所有**证据所在的节）

```
v1：一个点取第一节
v2：一个点属于它全部证据所在的节集合（band 集合）
```

原因：v1 会把跨节点的 band 钉死在最早那节，靠后的节池变薄 → 触发 `quiz_sources_shortfall`；更糟的是 `_prepare_from_units` 的 `missing` 判据会把"节里没点"当成"没提炼过"，对那些节**再跑一遍抽样提炼**，白烧调用。

**展示用的"主证据"单独定一条确定性规则**：`MIN(chunk_index)` 的那个块，只给详情页，不参与配额。

### 3.4 重提链路（v2 新增）

读侧判定顺序：

```
状态行不存在                    → 提炼
status = no_text_layer / gave_up → 返回 None（终态）
status = failed / empty          → retry_count < 2 时重提
status = ok                      → 比对 chunks_fingerprint：
                                    一致   → 直接用
                                    不一致 → 重提（块被重切过）
status = ok 但证据行数为 0        → 判定为"块被换掉了"，重提（不是 empty）
```

最后两条是 v2 修的：v1 会把"ok 但没证据"写成 `empty` 终态，S4 之后这份文件就永久不再提炼。

---

## 4. 接口

`GET /api/notebooks/{id}/files/{file_id}/knowledge-points`

- 语义：**这份文件贡献了哪些点**
- 字段：`point` / `chapter` / `page` / **`shared`**（这个点是否也被本笔记本其他文件贡献）
- 老行（无证据可推）回退读老列

---

## 5. 迁移 026

文件：`backend/migrations/026_notebook_knowledge_points.py`

1. 建两张新表
2. 建 `notebook_knowledge_extractions`（新形状），从旧表按"文件所属笔记本"展开复制
3. **数据搬运**（点与证据同事务成对建）：
   - 每个旧 `file_knowledge_points` 行 → 找它所属文件的每个笔记本
   - `normalize` 后 UPSERT 点（已存在则 append alias）
   - 用 `(file_id, section_idx, page)` 找回块 → 建证据
   - **找不到块 → 整行不建**（点也不建），计数并记日志
4. `quiz_set_knowledge_points` 加 `point_id` 列并回填（按 `set_id + 归一化名字` 匹配）；匹配不上留 NULL
5. `DROP TABLE file_knowledge_points`、`DROP TABLE file_knowledge_extractions`
6. 全部包 `to_regclass` 守卫（旧表已不存在时跳过），可重复执行
7. **新库路径**：走 `create_all`，没有旧表，第 3–5 步全部跳过

**备份**：`backend/.backups/026/`（gitignore），导出 `file_knowledge_points` 与 `file_knowledge_extractions` 两份 JSON。**不放 `docs/`**（那是代码树，不该有运行时数据）。

**对账（验收要用）**：搬运前行数 / 新点数 / 证据行数 / 跳过的整行数。

---

## 6. 验收（v2 重写）

| # | 用例 | 断言 | 改前 |
|---|---|---|---|
| 1 | 两份课件含同一概念 | 笔记本里 **1 条**，证据 **2 条**，`aliases` 有记录 | 2 条（红） |
| 2 | 勾两份课件出题 | `quizzes.source_chunk_ids` **跨两个文件的块**（不是看 `source_file_ids`——那是用户勾了什么，断言输入等于没证） | — |
| 3 | 同一文件在两本笔记本 | 两本各一份点；状态表两行 | — |
| 4 | 重跑提炼 | 点集与证据集不变；无孤儿点 | — |
| 5 | **共享点 GC** | 点被文件A、B共享 → A 重提后不再含它、B 仍含 → **点必须活** | — |
| 6 | **S4 重提链路** | 删掉块再读 → 判定为需要重提（不是 `empty` 终态） | 现在永久不再提炼（红） |
| 7 | 双写期老行 | `point_id IS NULL` 的老套卡，详情仍能显示章节/页码 | — |
| 8 | 新库 | 空库跑 `create_all` + 026，形状正确、无报错 | — |
| 9 | 迁移对账 | 搬运行数 = 证据行数；跳过数有日志 | — |
| 10 | 不回归 | 两套测试全绿（**不写具体数字**，本单会重写几个测试文件） | — |

---

## 7. 风险与裁决

### 7.1 同形不同义：**接受合并，但留痕**（v2 明示裁决）

`React`（前端框架）与 `ReAct`（agent 范式）归一化后都是 `react`，在笔记本内会合并。

025 的旧设计把 `section_idx` 放进唯一键来回避这件事（并有测试钉着）。v2 的裁决：

- **接受合并**，理由：笔记本内同名归一化即视为同一概念；拆开需要"消歧维度"，而提炼时没有可靠维度可给
- **留痕**：`aliases` 记录被合并的写法，`knowledge_point_merged` 日志记录两侧原名与来源文件
- **重写** `test_file_points_service.py:513` 那条测试：它钉的是"跨节不合并"，在笔记本级已不适用；改成"跨文件合并 + aliases 有两条 + 日志有记录"

### 7.2 其它风险

| 风险 | 处置 |
|---|---|
| 迁移丢数据 | 备份到 `backend/.backups/026/` + 回滚脚本（旧 DDL 逐列复刻，含 `section_key` 生成列） |
| 详情接口推导变慢 | 一次 LATERAL/DISTINCT ON 联查，几百行毫秒级；实现后实测一次并记录 |
| 薄弱节静默归零 | §2.4 读者清单逐条改，`point_id IS NULL` 回退老列 |

### 7.3 与 S4 的关系

S4 删块 → 证据级联清空 → `chunks_fingerprint` 不一致 → **自动重提**。这条链路本单已保证，S4 不再需要特殊处理。

---

## 8. 提交顺序

| 提交 | 内容 |
|---|---|
| c1 | 迁移 026（两张表 + 状态表改造 + 备份） |
| c2 | 复用 `_point_key`；服务层写笔记本级（事务外提炼 + 原子换证据 + GC） |
| c3 | 出题三条路径读新表；`point_id` 双写；`_section_usage` / `_weak_sections` 回退 |
| c4 | 接口贡献视图 + `shared` |
| c5 | 数据搬运与对账脚本 |
| c6 | 取证：跨文件合并、共享点 GC、S4 重提、aliases |

---

## 9. 不做

- 试卷题库与试卷标点（P2）
- 问答按勾选资料限定（P3）
- 判分改序号（P4）
- 删除 `quiz_set_knowledge_points` 的旧列（下一单）
