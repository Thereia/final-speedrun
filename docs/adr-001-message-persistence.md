# ADR-001 对话消息如何持久化

- 状态：提议（待用户确认后执行）
- 日期：2026-11-17
- 决策者：项目负责人（用户）+ 技术调研（助手）

---

## 一、背景

项目正在把数据模型从「文档归属用户」改为「文档归属笔记本」（NotebookLM 式）。改造必须同时解决三个现存问题：

1. **重启丢历史**：`agent/graph.py:77` 用 `MemorySaver()`，对话状态只存在进程内存里，重启即失。
2. **没有历史会话列表**：`sessions` 表建了但从未写入（实测 0 行），`conversation_checkpoints` 同样 0 行。
3. **前端刷新丢对话**：`messages` 只活在 Pinia 内存中。

现状核实（读代码，非推断）：

| 事实 | 位置 |
|---|---|
| `graph` 是模块级单例，`MemorySaver` 硬编码 | `agent/graph.py:77,83` |
| lifespan 只初始化 DB 与 Redis，不碰图 | `main.py:28-36` |
| `chat_service` 已支持 graph 注入（`graph=None` 时取单例） | `services/chat_service.py:132` |
| `_initial_state` **只放本轮一条消息**，历史靠 checkpointer 的 `add_messages` 累积 | `services/chat_service.py:109` |
| 会话归属校验靠 Redis `session:{id}:uid` | `services/chat_service.py:76-98` |

最后一条是关键技术事实：**当前多轮上下文完全依赖 checkpointer**。换掉它，`_initial_state` 必须改成显式加载历史。

---

## 二、候选方案

### 方案 A：使用 LangGraph 官方 `AsyncPostgresSaver`

- 装 `langgraph-checkpoint-postgres`，`MemorySaver` → `AsyncPostgresSaver`
- 消息由 LangGraph 自己写入 `checkpoints` / `checkpoint_blobs` / `checkpoint_writes`
- 只自建 `conversations` 表存元信息（notebook 归属、标题、时间）
- 读历史：`graph.aget_state({"configurable":{"thread_id": cid}})` → `state.values["messages"]`

### 方案 B：自建 `messages` 表 + 移除 checkpointer

- `messages(id, conversation_id, role, content, sources, created_at)`
- 每轮从 DB 读历史，拼成 `_initial_state["messages"]` 喂图
- `compile()` **不传 checkpointer**

### 方案 C（被否决）：两者并用

checkpointer 存图状态 + 自建表存消息。生产上确实常见，但对我们意味着**每条消息写两遍**，且两份数据可能不一致。用户明确反对堆屎山，此方案不采纳。

---

## 三、实测证据

以下均为本机实测（真实 PostgreSQL 18.7，`langgraph-checkpoint-postgres==3.2.1`）。

### 1. 方案 A 能工作，但有两个硬约束

| 验证项 | 结果 |
|---|---|
| `stream_mode=["custom","values"]` 下 checkpointer 正常 | ✅ 3 轮对话，custom 事件（stage/token）逐条收到 |
| `aget_state` 取回历史可靠 | ✅ 6 条消息按 `human/ai` 正确顺序返回 |
| **Windows ProactorEventLoop 下 psycopg 异步** | ❌ `InterfaceError: Psycopg cannot use the 'ProactorEventLoop'` |
| 换 `WindowsSelectorEventLoopPolicy` 后 | ✅ 探针与 uvicorn 均正常（health 200） |

**事件循环陷阱的严重性**（读了 uvicorn 源码）：

```python
# uvicorn/loops/asyncio.py
if sys.platform == "win32" and not use_subprocess:
    return asyncio.ProactorEventLoop   # ← Windows 默认走这里
# uvicorn/config.py
use_subprocess = bool(self.reload or self.workers > 1)
```

结论：Windows 上 `uvicorn main:app`（不带 `--reload`）用 Proactor → psycopg 异步在第一次写 checkpoint 时崩。带 `--reload`（走 Selector）才正常。本项目 `Dockerfile` 的 CMD 正是不带 `--reload` 的形式 —— 容器是 Linux 所以没事，但**本机若照文档手动敲 `uvicorn main:app` 就会炸**。

### 2. 方案 A 的存储放大

2 节点图跑 3 轮对话（实测）：

```
checkpoints:       12 行   → 每轮 4 行
checkpoint_blobs:   9 行   → messages channel 3 个版本
checkpoint_writes: 15 行
messages channel 累计 12546 字节，单条最大 1213 字节
```

`messages` channel 的每个版本都序列化**当时的完整消息列表**，因此单会话存储是 **O(n²)**（n = 消息数）。本项目 8 节点图按同规律推断约每轮 8~10 个 checkpoint（**推断，未实测全图**）。

对当前规模无所谓；但这个增长曲线是结构性的，不是配置问题。

### 3. 方案 B 的技术前提与陷阱

| 验证项 | 结果 |
|---|---|
| 不传 checkpointer 时 `astream` + `custom` 事件 | ✅ 正常 |
| 传入完整历史后消息顺序与条数 | ✅ 4 条，`human/ai` 交替，无重复 |
| **保留 `MemorySaver` 同时又传全量历史** | ❌ **重复叠加**：2 条 → 6 条（应为 4） |

第三条是方案 B 的必守约束：`add_messages` 按消息 ID 去重，但每轮从 DB 重建的 `HumanMessage` 是**新对象、新 ID**，于是被追加而不是替换。所以选 B 必须把 checkpointer 去掉，不能两存。

---

## 四、决策

**采用方案 B：自建 `messages` 表，并移除 checkpointer。**

### 理由（针对本项目，不是泛泛的最佳实践）

1. **`conversations` 表反正要建。** 会话列表需要「属于哪个笔记本、标题、最后消息时间」，这些 checkpointer 里没有——`thread_id` 只是一个字符串。既然元信息表躲不掉，消息再借框架存，等于两套心智模型。

2. **消息要能按条取，而不只是整段取。** 历史列表、消息分页、「这条回答引用了哪些切片」都需要按行访问。方案 A 要整段反序列化再在 Python 里切；方案 B 一条 SQL。

3. **`sources` 有天然位置。** 方案 A 得塞进 `AIMessage.additional_kwargs`；方案 B 就是一个 JSONB 列，语义直白。

4. **避开 Windows 事件循环地雷。** 方案 A 的失败模式是「特定启动方式下才炸」——这类环境相关问题最难排查，也最容易在演示当天出事。

5. **存储曲线线性，而非 O(n²)。**

6. **面试可讲性更强。** 「把对话历史抽象成 conversations/messages 两张表，每轮从库里重建上下文喂给图」是产品里普遍的做法（ChatGPT 用 `conversation.mapping` 树、LibreChat/Open WebUI 用带 `parentId` 的消息表），有据可依；「我启用了框架的 checkpointer」听起来像配置项，不像设计。

### 我们放弃了什么（诚实记录）

- **图状态不持久化**：`retry_count`、中间节点产物在进程重启后丢失。本项目**不需要断点续跑**（单轮无人工中断点），不构成损失。
- **时间旅行/分支**：checkpointer 天然支持从任意 checkpoint 分叉。我们不做分支功能（用户已明确否决 `parent_id`），放弃它是合理的。
- 若将来真需要，`ALTER TABLE messages ADD COLUMN parent_id UUID` 一条语句即可，且已有线性历史回填简单（父节点即上一条）。

---

## 五、最终数据模型

```sql
-- 未改动
users (id UUID PK, username VARCHAR(100) UNIQUE, hashed_password, is_active, created_at)
user_preferences (user_id VARCHAR(255) PK, output_format, depth,
                  example_quality_threshold, preferred_tools, updated_at)

-- 新增
CREATE TABLE notebooks (
    id UUID PRIMARY KEY,
    user_id VARCHAR(255) NOT NULL,          -- JWT 里的 username
    title VARCHAR(200) NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT now(),
    updated_at TIMESTAMP NOT NULL DEFAULT now()
);
CREATE INDEX ix_notebooks_user ON notebooks(user_id);

CREATE TABLE files (
    id UUID PRIMARY KEY,
    user_id VARCHAR(255) NOT NULL,
    sha256 CHAR(64) NOT NULL,
    original_filename VARCHAR(500) NOT NULL,
    doc_type VARCHAR(20) NOT NULL,          -- pdf / docx
    file_path VARCHAR(1000) NOT NULL,
    size BIGINT NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT now(),
    CONSTRAINT uq_files_user_sha UNIQUE (user_id, sha256)
);

CREATE TABLE chunks (
    id UUID PRIMARY KEY,
    file_id UUID NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    chunk_index INTEGER NOT NULL,
    content TEXT NOT NULL,
    embedding VECTOR(2048),
    page_number INTEGER,
    created_at TIMESTAMP NOT NULL DEFAULT now()
);
CREATE INDEX ix_chunks_file ON chunks(file_id);

CREATE TABLE notebook_files (
    id UUID PRIMARY KEY,
    notebook_id UUID NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
    file_id UUID NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    display_name VARCHAR(500),              -- 本笔记本内的名字，空则回落到 original_filename
    added_at TIMESTAMP NOT NULL DEFAULT now(),
    CONSTRAINT uq_notebook_file UNIQUE (notebook_id, file_id)
);
CREATE INDEX ix_nf_file ON notebook_files(file_id);

CREATE TABLE conversations (
    id UUID PRIMARY KEY,
    notebook_id UUID NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
    title VARCHAR(200),
    created_at TIMESTAMP NOT NULL DEFAULT now(),
    last_message_at TIMESTAMP
);
CREATE INDEX ix_conv_notebook ON conversations(notebook_id, last_message_at DESC);

CREATE TABLE messages (
    id UUID PRIMARY KEY,
    conversation_id UUID NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role VARCHAR(20) NOT NULL,              -- user / assistant
    content TEXT NOT NULL,
    sources JSONB,
    created_at TIMESTAMP NOT NULL DEFAULT now()
);
CREATE INDEX ix_messages_conv ON messages(conversation_id, created_at);
```

**删除**：`documents`、`document_chunks`、`sessions`、`conversation_checkpoints`、`category` 概念。

**关于 `user_id` 用字符串而非 UUID 外键**：现有 JWT 的 `sub` 就是 username，全链路服务层都以字符串传递。改成 `users.id` 的 UUID 外键会波及 auth 与所有服务。保持一致、避免无谓扩散，记录为已知取舍：`username` 有唯一索引，关联语义等价。

**删除语义**：`notebook_files` 引用计数归零时才删 `files` 行与 `chunks`（`ON DELETE CASCADE` 自动带走切片）。

---

## 六、API 契约（前端按此实现，不必等后端）

统一前缀 `/api`，除登录外均需 `Authorization: Bearer <access_token>`。

```
POST   /notebooks
  body: {"title": "操作系统复习"}
  200:  {"notebook_id": "uuid", "title": "...", "created_at": "ISO", "file_count": 0}

GET    /notebooks
  200:  {"notebooks": [
          {"notebook_id": "uuid", "title": "...", "created_at": "ISO",
           "updated_at": "ISO", "file_count": 3}
        ]}

GET    /notebooks/{notebook_id}
  200:  {"notebook_id": "...", "title": "...", "created_at": "ISO",
         "files": [
           {"file_id": "uuid", "title": "os-ch3.docx", "doc_type": "docx",
            "chunk_count": 3, "added_at": "ISO"}
         ]}

PATCH  /notebooks/{notebook_id}
  body: {"title": "新名字"} → 200 同 GET 单体的精简版

DELETE /notebooks/{notebook_id} → 204

POST   /notebooks/{notebook_id}/files      (multipart/form-data，字段名 file)
  200:  {"file_id": "uuid", "title": "os-ch3.docx",
         "chunk_count": 3, "deduped": true}

DELETE /notebooks/{notebook_id}/files/{file_id} → 204

POST   /notebooks/{notebook_id}/chat/stream
  body: {"message": "...", "learning_path": "A|B|C", "conversation_id": "uuid|null"}
  200:  text/event-stream，帧契约与现有一致：
        {"type":"stage","stage":"<id>","label":"中文"}
        {"type":"sources","sources":[{"doc_title","chunk_index","score","content"}]}
        {"type":"token","text":"..."}
        {"type":"done","conversation_id":"uuid","knowledge_points":[...],"selected_tools":[...]}
        {"type":"error","message":"..."}

GET    /notebooks/{notebook_id}/conversations
  200:  {"conversations": [
          {"conversation_id": "uuid", "title": "...",
           "created_at": "ISO", "last_message_at": "ISO", "message_count": 4}
        ]}

GET    /notebooks/{notebook_id}/conversations/{conversation_id}/messages
  200:  {"messages": [
          {"role": "user", "content": "...", "created_at": "ISO", "sources": null},
          {"role": "assistant", "content": "...", "created_at": "ISO",
           "sources": [{"doc_title","chunk_index","score","content"}]}
        ]}
```

变更点相对现状：`document_ids` 从 chat 请求体消失（笔记本内所有文件即上下文）；`session_id` 改名 `conversation_id`；`done` 帧的 `session_id` 字段改名 `conversation_id`。

---

## 七、任务拆分

### 文件归属（两两不重叠）

| 任务 | 独占文件 |
|---|---|
| T1 | `storage/models.py`、`migrations/**`、`services/notebook_service.py`、`services/file_service.py`、`api/notebooks.py`、`api/files.py`、`parsers/ingestion.py`、`tests/test_notebooks_api.py`、`tests/test_file_dedup.py` |
| T3 | `services/chat_service.py`、`api/chat.py`、`api/documents.py`(删除)、`agent/graph.py`、`agent/nodes.py`、`agent/state.py`、`tests/test_chat_stream.py`、**`tests/test_integration.py`（唯一主人）**、`tests/test_chat_history_*.py`（2026-11-19 拆成 unit / db 两个文件） |
| T2 | `views/NotebooksHome.vue`、`views/NotebookWorkspace.vue`、`stores/notebooks.ts`、`api/notebooks.ts`、`components/NotebookCard.vue`、`App.vue` |
| T4 | `frontend/src` 其余：`stores/chat.ts`、`stores/files.ts`、`api/chat.ts`、`api/files.ts`、`components/ChatBox/**`、`components/FilePanel/**`、`types/index.ts` |

**`storage/models.py` 由 T1 与 T3 先后修改**：T1 加新表、T3 删旧表。二者是串行依赖（T3 依赖 T1），不构成并发冲突。

### DAG

```
Wave 1   T1 后端数据层+笔记本/文件 API   ∥   T2 前端笔记本列表页(mock)
Wave 2   T3 后端对话改造+消息持久化       ∥   T4 前端接真实 API
Wave 3   T5 全链路验收
```

### 各任务验收标准

**T1 · 数据模型重建 + 迁移 + 笔记本/文件 API**

1. 新建五张表（notebooks / files / chunks / notebook_files / conversations），`messages` 由 T3 建还是 T1 建需明确——**统一由 T1 建全部六张表**，T3 只写读写逻辑。
2. 迁移脚本 `migrations/001_notebooks.py` 可重复执行：为每个拥有文档的用户建「默认笔记本」，把现有 `documents` 转成 `files` + `notebook_files` + `chunks`。
3. 同一 PDF 在同一用户下二次上传：返回 `deduped: true`，**不新增 files 行、不重新 embedding**（用日志或 SQL 计数断言）。
4. `DELETE /notebooks/{nid}/files/{fid}`：只删关系；当该 file 在 `notebook_files` 中引用归零时才删 `files` 行与 `chunks`。
5. 旧 `documents` 相关代码在本任务结束时**保持可用**（双轨期），`pytest tests/ -q` 全绿。
6. 越权访问他人笔记本返回 403，不存在返回 404，均走统一 envelope。

**T2 · 前端笔记本列表页 + 工作区（mock API）**

1. 登录后落在笔记本卡片列表页（卡片含标题、创建时间、来源数、「新建笔记本」按钮）。
2. 点卡片进入工作区；无笔记本时显示空态。
3. 全程用 vitest mock 数据，不依赖真实后端。
4. 不修改 `stores/chat.ts`、`components/ChatBox/**`、`types/index.ts`（属 T4）。
5. `pnpm run test` 与 `pnpm run build` 通过。

**T3 · 对话改造 + 消息持久化 + 移除 checkpointer**

1. `agent/graph.py` 的 `compile()` **不再传 checkpointer**；`MemorySaver` 引用删除。
2. 每轮从 `messages` 表读该会话历史（按 `created_at` 升序），拼进 `_initial_state["messages"]`。
3. 该轮 user 消息与 assistant 回复各写一条 `messages` 行；assistant 行带 `sources`。
4. `done` 帧字段 `session_id` → `conversation_id`；新会话自动建 `conversations` 行。
5. 检索只命中当前笔记本内的文件（`chunks JOIN notebook_files WHERE notebook_id = ?`）。
6. 删除旧 `api/documents.py`、旧 `documents`/`document_chunks`/`sessions` 模型与表。
7. **实测**：`conversation_checkpoints` 不再被写入；重启服务后历史消息仍可读。
8. `pytest tests/ -q` 全绿；`tests/test_integration.py` 由本任务唯一修改。

**T4 · 前端接真实 API**

1. 上传不再有「类别」下拉；上传后文件出现在当前笔记本。
2. 取消「勾选」机制：进入笔记本即使用其中全部文件。
3. 流式渲染、来源展示、取消、等待计时保留；`done` 用 `conversation_id`。
4. 左侧会话列表可切换历史会话，切换后消息从后端加载。
5. `pnpm run test` 与 `pnpm run build` 通过。

**T5 · 验收**

1. 真实 PG/Redis/LLM 走通：注册 → 建笔记本 → 上传 → 提问（流式）→ 来源可见 → 追问 → **重启服务** → 历史会话与消息仍在。
2. 同一 PDF 上传到两个笔记本：第二次 `deduped=true`，且两个笔记本都能检索到内容。
3. 删除笔记本后其文件不再出现在检索中。
4. 回归：后端与前端测试全绿，条目数不低于改造前（157 / 61）。

---

## 八、后果

**正面**

- 重启不丢历史；会话列表与历史消息可查。
- 消息存储线性增长，`sources` 有明确的列位置。
- 移除 `MemorySaver` 后，多轮上下文来源单一、可测（测试不需要真 checkpointer）。
- 不再有 psycopg / 事件循环的平台差异。

**负面**

- `_initial_state` 从「只放本轮消息」改为「显式加载历史」，多一处必须保证正确的地方（顺序、条数上限）。
- 失去图状态持久化与时间旅行（本项目不需要）。
- 需要自己维护「历史条数上限」，否则长会话会把 prompt 撑爆——建议取最近 20 条或按 token 预算截断（T3 需实现并在验收中体现）。

**后续可做（不在本次范围）**

- 会话标题自动生成（取首条用户消息前 30 字即可，无需 LLM）。
- 消息分页（当前一次性返回全部）。
- 分支：`ALTER TABLE messages ADD COLUMN parent_id UUID`。
