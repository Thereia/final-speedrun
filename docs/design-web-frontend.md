# Web 前端 + 后端补丁设计文档

> 目标：在现有 FastAPI 后端基础上，补齐 document list 接口 + 文档过滤对话，
> 然后用 Vue 3 + TypeScript 实现完整的单页应用前端。

---

## 一、后端补丁（3 处）

### 1. `GET /api/documents/list` — 文档列表接口

**新增文件**：只改 `backend/api/documents.py`，不改其他文件。

**路由**：
```
GET /documents/list?user_id=xxx&category=xxx
```

**Query 参数**：
| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| user_id | str | 否，默认 "default_user" | 用户 ID |
| category | str | 否 | 按类别过滤（课件/试卷/作业），不传则返回全部 |

**响应**：
```json
{
  "documents": [
    {
      "document_id": "uuid字符串",
      "title": "文档标题",
      "category": "课件",
      "doc_type": "pdf",
      "chunk_count": 42,
      "created_at": "2024-01-01T00:00:00"
    }
  ],
  "total": 3
}
```

**数据库查询**（写在 `DocumentIngestionService.list_documents` 方法里）：
```sql
SELECT
    d.id          AS document_id,
    d.title,
    d.category,
    d.doc_type,
    COUNT(dc.id)  AS chunk_count,
    d.created_at
FROM documents d
LEFT JOIN document_chunks dc ON dc.document_id = d.id
WHERE d.user_id = :user_id
  [AND d.category = :category -- 仅当 category 参数传入时附加]
GROUP BY d.id
ORDER BY d.created_at DESC
```

**注意**：
- `DocumentIngestionService` 里新增 `list_documents(user_id, category=None)` 方法，API 层只调用它，不直接写 SQL
- 路由函数名：`list_documents`，避免与 `search_documents` 混淆

---

### 2. `ChatRequest` 新增 `document_ids` 字段

**改动文件**：`backend/api/chat.py`

```python
class ChatRequest(BaseModel):
    user_id: str = "default_user"
    session_id: str = ""
    message: str
    learning_path: Literal["A", "B", "C"] = "C"
    document_ids: list[str] | None = None   # 新增：限定检索范围，None 表示全量
```

`ChatResponse` 不变。

**调用时把 `document_ids` 传入 `AgentState`**：
```python
initial_state: AgentState = {
    ...
    "document_ids": req.document_ids,   # None 或 list[str]
    ...
}
```

---

### 3. `AgentState` + `retrieve_documents` 节点支持文档过滤

**改动文件**：
- `backend/agent/state.py` — 新增字段 `document_ids: list[str] | None`
- `backend/agent/nodes.py` — `retrieve_documents` 节点读取该字段，传入 `search`
- `backend/parsers/ingestion.py` — `search` 方法新增 `document_ids` 参数

**`AgentState` 新增字段**：
```python
document_ids: list[str] | None   # 限定检索的文档 ID，None = 全量
```

**`retrieve_documents` 节点改动**：
```python
async def retrieve_documents(state: AgentState) -> AgentState:
    last_message = state["messages"][-1].content if state["messages"] else ""
    results = await _ingestion.search(
        query=last_message,
        user_id=state["user_id"],
        limit=5,
        document_ids=state.get("document_ids"),   # 透传过滤条件
    )
    return {**state, "retrieved_context": results}
```

**`ingestion.search` 方法改动**（新增 `document_ids` 参数）：
```python
async def search(
    self,
    query: str,
    user_id: str,
    limit: int = 5,
    document_ids: list[str] | None = None,   # 新增
) -> list[dict]:
```

SQL 里追加过滤条件（仅当 `document_ids` 不为 None 时）：
```sql
-- 在 WHERE 子句追加：
AND dc.document_id = ANY(:doc_ids::uuid[])
-- 参数 doc_ids 传入 document_ids 列表
```

---

## 二、后端路由前缀调整（生产单体部署必须）

所有后端路由统一加 `/api` 前缀，防止生产环境与前端路由冲突。

**改动文件**：`backend/main.py`

```python
# 挂载路由时加前缀
app.include_router(documents_router, prefix="/api")
app.include_router(chat_router, prefix="/api")
app.include_router(preferences_router, prefix="/api")

# health 接口也移到 /api/health
@app.get("/api/health")
async def health():
    return {"status": "healthy"}

# 生产环境：前端静态文件挂载（开发时不激活）
import os
if os.getenv("SERVE_FRONTEND", "false").lower() == "true":
    from fastapi.staticfiles import StaticFiles
    app.mount("/", StaticFiles(directory="frontend/dist", html=True), name="frontend")

# CORS（开发时允许 5173，生产同源不需要）
from fastapi.middleware.cors import CORSMiddleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
```

**注意**：
- `documents_router` 本身 `prefix="/documents"`，`include_router` 再加 `prefix="/api"` 后，完整路径变成 `/api/documents/...`
- 同理：`/api/chat/`、`/api/preferences/`

---

## 三、前端架构

### 目录结构

```
frontend/
├── src/
│   ├── api/                    # 后端接口封装（axios）
│   │   ├── index.ts            # axios 实例，baseURL 和拦截器
│   │   ├── chat.ts             # POST /api/chat/
│   │   └── documents.ts        # GET/POST /api/documents/*
│   ├── components/
│   │   ├── ChatBox/
│   │   │   ├── index.vue       # 整体容器
│   │   │   ├── MessageList.vue # 消息列表，支持 Markdown 渲染
│   │   │   └── InputBar.vue    # 输入框 + 发送按钮
│   │   ├── DocumentPanel/
│   │   │   ├── index.vue       # 整体容器（左侧面板）
│   │   │   ├── UploadZone.vue  # 拖拽/点击上传
│   │   │   ├── DocumentList.vue # 文档列表，带复选框
│   │   │   └── EmptyState.vue  # 无文档时的引导提示
│   │   └── LearningPathToggle/
│   │       └── index.vue       # A/B/C 三个模式切换按钮
│   ├── views/
│   │   └── Home.vue            # 单页主界面（左右分栏布局）
│   ├── stores/
│   │   ├── chat.ts             # 对话历史、当前 session_id
│   │   └── documents.ts        # 文档列表、选中的 document_ids
│   ├── types/
│   │   └── index.ts            # TS 类型定义（Document、Message、ChatRequest 等）
│   ├── App.vue
│   └── main.ts
├── index.html
├── vite.config.ts              # 开发代理 /api → localhost:8000
├── package.json
└── tsconfig.json
```

### 组件职责说明

**`views/Home.vue`**
- 左右两栏布局：左侧 `DocumentPanel`，右侧 `ChatBox`，顶部 `LearningPathToggle`
- 不包含业务逻辑，只做布局和组件组合
- 只通过 `stores` 读取和修改状态，不直接调用 API

**`DocumentPanel`**
- 显示当前用户所有已上传文档
- 每个文档有复选框，选中状态写入 `documents store`
- 支持上传新文档（拖拽或点击），上传完成后刷新列表
- 支持按类别筛选（课件/试卷/作业/全部）

**`ChatBox`**
- 显示当前会话的消息历史（用户消息 + AI 回复）
- AI 回复支持 Markdown 渲染（使用 `markdown-it`）
- 发送时从 `documents store` 读取已选中的 `document_ids`，从 `chat store` 读取当前 `learning_path`，组装 `ChatRequest` 发送
- 保持会话连续性：发送时携带 `session_id`，首次发送后把返回的 `session_id` 存入 `chat store`

**`LearningPathToggle`**
- 三个按钮：「日常解释 C」「深度理解 A」「考试专注 B」
- 切换时写入 `chat store`，不触发任何 API 调用

---

### API 层约定（`src/api/`）

**`api/index.ts`**：
```typescript
// axios 实例
// baseURL: '/api'（相对路径，开发时 Vite 代理转发，生产时同源）
// 请求头：Content-Type: application/json
// 错误拦截：统一弹出错误提示
```

**`api/documents.ts`** 导出：
```typescript
listDocuments(userId?: string, category?: string): Promise<ListDocumentsResponse>
uploadDocument(file: File, userId?: string, category?: string): Promise<UploadResponse>
searchDocuments(query: string, userId?: string, limit?: number): Promise<SearchResponse>
```

**`api/chat.ts`** 导出：
```typescript
sendMessage(req: ChatRequest): Promise<ChatResponse>
```

**TS 类型定义**（`src/types/index.ts`）：
```typescript
interface Document {
  document_id: string
  title: string
  category: string
  doc_type: string
  chunk_count: number
  created_at: string
}

interface Message {
  id: string         // 前端自增 ID，用于列表 key
  role: 'user' | 'assistant'
  content: string
  knowledge_points?: string[]
  selected_tools?: string[]
  timestamp: string
}

interface ChatRequest {
  user_id?: string
  session_id?: string
  message: string
  learning_path: 'A' | 'B' | 'C'
  document_ids?: string[]   // 选中文档 ID，undefined 表示全量
}

interface ChatResponse {
  session_id: string
  response: string
  knowledge_points: string[]
  selected_tools: string[]
}
```

---

### Store 设计（Pinia）

**`stores/documents.ts`**：
```typescript
state: {
  documents: Document[]       // 完整文档列表
  selectedIds: Set<string>    // 已选中的 document_id
  isLoading: boolean
  uploadProgress: number      // 0-100，上传进度
}
actions:
  fetchDocuments()            // 调用 listDocuments，刷新 documents
  toggleSelect(id: string)    // 切换选中状态
  selectAll()
  clearSelection()
  upload(file, category)      // 调用 uploadDocument，完成后 fetchDocuments
```

**`stores/chat.ts`**：
```typescript
state: {
  messages: Message[]
  sessionId: string | null    // null = 新会话，发送首条消息后由后端返回
  learningPath: 'A' | 'B' | 'C'
  isLoading: boolean
}
actions:
  send(content: string)       // 组装 ChatRequest（含 selectedIds + learningPath），调用 sendMessage
  setLearningPath(path)
  reset()                     // 清空消息 + sessionId（开启新会话）
```

---

## 四、Vite 配置

**`frontend/vite.config.ts`**：
```typescript
export default {
  server: {
    proxy: {
      '/api': {
        target: 'http://localhost:8000',
        changeOrigin: true,
      }
    }
  }
}
```

---

## 五、依赖清单

```json
{
  "dependencies": {
    "vue": "^3.4.0",
    "pinia": "^2.1.0",
    "axios": "^1.7.0",
    "markdown-it": "^14.0.0",
    "@vueuse/core": "^10.0.0"
  },
  "devDependencies": {
    "@vitejs/plugin-vue": "^5.0.0",
    "typescript": "^5.3.0",
    "vite": "^5.0.0",
    "@types/markdown-it": "^14.0.0"
  }
}
```

**不引入 UI 框架**（Element Plus / Ant Design Vue 等），全部自写样式，原因：
1. 体积小，部署简单
2. 样式完全可控，不会有"AI 做的"感觉
3. 对于这个规模的应用，自写 CSS 比配置 UI 框架更快

---

## 六、Docker 生产部署

**目标**：单个 Docker 镜像，前端 dist 嵌入后端，`docker-compose up` 一键启动。

**构建方式**（多阶段 Dockerfile）：
```
Stage 1：node:20-alpine  →  前端 pnpm build  →  dist/
Stage 2：python:3.11-slim  →  pip install  →  copy dist/  →  uvicorn
```

**`backend/main.py` 通过环境变量 `SERVE_FRONTEND=true` 控制是否挂载 `StaticFiles`**，这样开发时不影响。

---

## 七、验收标准

### 后端

- [ ] `GET /api/documents/list` 返回 200，`documents` 数组结构正确
- [ ] `POST /api/chat/` 传 `document_ids=["xxx"]` 时，Agent 只在该文档内检索（通过搜索结果的 `doc_title` 验证）
- [ ] `POST /api/chat/` 传 `document_ids=null` 或不传时，行为与原来一致（全量检索）
- [ ] 所有路由路径正确带 `/api` 前缀，`GET /api/health` 返回 200

### 前端

- [ ] 应用首次加载：文档面板显示文档列表（或空状态引导）
- [ ] 上传 PDF/DOCX：上传成功后文档列表刷新，新文档出现
- [ ] 切换学习模式：A/B/C 按钮高亮正确
- [ ] 勾选文档 → 发送消息：Network 请求里 `document_ids` 包含勾选项
- [ ] 不勾选文档 → 发送消息：Network 请求里 `document_ids` 为 `undefined` 或不传
- [ ] 多轮对话：`session_id` 在同一会话内保持一致
- [ ] 点击「新对话」：`session_id` 重置，消息列表清空
