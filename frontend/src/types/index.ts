/**
 * 前端类型定义：与后端 Pydantic 模型一一对应。
 *
 * 后端来源：
 * - `Document` / `ListDocumentsResponse`：`backend/api/documents.py` 的 `list_documents` 接口
 * - `UploadResponse`：`backend/api/documents.py` 的 `UploadResponse`
 * - `SearchResult` / `SearchResponse`：`backend/api/documents.py` 的 `search_documents` 接口
 * - `ChatRequest` / `ChatResponse`：`backend/api/chat.py`
 */

/** 文档元信息（GET /api/documents/list 的 documents 元素） */
export interface Document {
  document_id: string
  title: string
  /**
   * 文档类别（课件/试卷/作业）。
   * 后端 `DocumentItem.category` 与 `documents.category` 列均允许为空（历史数据可能是 null），
   * 展示时需要兜底，例如 `doc.category ?? '未分类'`。
   */
  category: string | null
  doc_type: string
  chunk_count: number
  /** 上传时间 ISO 字符串；后端 `created_at` 列可为空（历史数据） */
  created_at: string | null
}

/** GET /api/documents/list 响应 */
export interface ListDocumentsResponse {
  documents: Document[]
  total: number
}

/** POST /api/documents/upload 响应（chunks 为入库切片数，后端解析完成前可能为 0） */
export interface UploadResponse {
  document_id: string
  title: string
  chunks: number
}

/** 语义检索命中的单个切片（GET /api/documents/search 的 results 元素） */
export interface SearchResult {
  content: string
  page_number: number | null
  chunk_index: number
  doc_title: string
  /** 与 Document.category 一致：后端该字段可为空 */
  category: string | null
  score: number
}

/** GET /api/documents/search 响应 */
export interface SearchResponse {
  results: SearchResult[]
}

/** 消息角色 */
export type MessageRole = 'user' | 'assistant'

/** 前端消息模型（仅用于聊天列表渲染，不直接提交给后端） */
export interface Message {
  /** 前端自增 ID，用于列表 key */
  id: string
  role: MessageRole
  content: string
  knowledge_points?: string[]
  selected_tools?: string[]
  timestamp: string
}

/** 学习路径：A 深度理解 / B 考试专注 / C 日常解释 */
export type LearningPath = 'A' | 'B' | 'C'

/** POST /api/chat/ 请求体 */
export interface ChatRequest {
  user_id?: string
  session_id?: string
  message: string
  learning_path: LearningPath
  /** 选中文档 ID；undefined 表示全量检索 */
  document_ids?: string[]
}

/** 发送对话时可选的控制项（不参与 JSON 序列化） */
export interface ChatOptions {
  /** 取消在途请求用的信号，不发给后端 */
  signal?: AbortSignal
}

/** POST /api/chat/ 响应 */
export interface ChatResponse {
  session_id: string
  response: string
  knowledge_points: string[]
  selected_tools: string[]
}
