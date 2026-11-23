/**
 * 前端类型定义：与后端接口契约一一对应。
 *
 * 数据模型见 docs/adr-001-message-persistence.md：
 * - 笔记本 / 文件类型定义在 `api/notebooks.ts`（与 T2 保持一致）
 * - 对话与历史消息类型在这里，契约来源：
 *   - `ChatStreamEvent`：`backend/agent/events.py`（SSE 帧的唯一定义处）
 *   - `ConversationSummary` / `ChatHistoryMessage`：ADR-001 第六节
 */

/** 消息角色 */
export type MessageRole = 'user' | 'assistant'

/**
 * 回答引用的检索片段（对应后端 agent/events.py 的 SOURCE_FIELDS）。
 *
 * `file_id` / `page_number` 是后追加的「原文定位」字段：旧历史消息里没有，
 * 所以必须可选（缺了就是这个片段点不开原文）。
 */
export interface ChatSource {
  doc_title: string
  /** 切片在文档内的序号（0 起，展示时 +1） */
  chunk_index: number
  /** 向量相似度，0~1；后端已四舍五入到 4 位 */
  score: number
  content: string
  /** 片段所属文件，用于取原文件；旧消息没有这个字段 */
  file_id?: string | null
  /** 片段所在页码（PDF 才有，DOCX 为 null）；旧消息没有这个字段 */
  page_number?: number | null
  /** 本轮证据编号（正文里的 [n] 与它对应）；旧消息没有 */
  number?: number | null
}

/** 前端消息模型（仅用于聊天列表渲染，不直接提交给后端） */
export interface Message {
  /** 前端自增 ID（历史消息用 conversation+序号），用于列表 key */
  id: string
  role: MessageRole
  content: string
  knowledge_points?: string[]
  selected_tools?: string[]
  /** assistant 消息本轮引用的检索来源 */
  sources?: ChatSource[]
  /** 是否为正在接收 token 的流式消息（渲染光标用） */
  streaming?: boolean
  /** 本轮实际经过的处理阶段（中文文案，按到达顺序），用于展示「本轮流程」 */
  stages?: string[]
  timestamp: string
  /** 本轮校验出的越界引用编号（只标记，不改正文） */
  invalidCitations?: number[]
}

/** 学习路径：A 深度理解 / B 考试专注 / C 日常解释 */
export type LearningPath = 'A' | 'B' | 'C'

/** 从后端历史消息映射出来的单条记录（GET .../messages 的 messages 元素） */
export interface ChatHistoryMessage {
  role: MessageRole
  content: string
  created_at: string
  /** user 消息为 null；assistant 消息可能带引用来源 */
  sources: ChatSource[] | null
  /** 本轮经过的处理阶段（assistant 才有）；缺了它历史会话就看不到流程框 */
  stages?: string[] | null
  /**
   * 本轮选中的工具名（assistant 才有，旧消息是 null）。
   * 这一列是后加的：不映射的话历史会话永远看不到「工具：…」那一行。
   */
  selected_tools?: string[] | null
}

/** 会话摘要（GET /notebooks/{id}/conversations 的 conversations 元素） */
export interface ConversationSummary {
  conversation_id: string
  /** 老数据可能没有标题：后端这个字段是可空的 */
  title: string | null
  created_at: string
  last_message_at: string | null
  message_count: number
  /** 置顶会话排最前；后端排序口径是 is_pinned DESC, last_message_at DESC */
  is_pinned: boolean
  /**
   * 已归档的会话在界面上归到列表底部的折叠分组。
   * 列表接口仍返回全部会话，分组由前端按这个字段自己切。
   */
  is_archived: boolean
}

/** PATCH /notebooks/{id}/conversations/{cid} 请求体：title / is_pinned / is_archived 至少给一个 */
export interface ConversationUpdate {
  title?: string
  is_pinned?: boolean
  is_archived?: boolean
}

/** POST /notebooks/{id}/chat/stream 请求体（归属人由后端从 JWT 取） */
export interface ChatRequest {
  message: string
  learning_path: LearningPath
  /** null/undefined = 新会话；复用已有会话时先校验归属 */
  conversation_id?: string
  /**
   * 重新生成上一条回答：message 会被后端忽略（提问从库里取），
   * 末尾那条 assistant 被新回答原地替换、不新增用户消息。
   */
  regenerate?: boolean
}

/** 发送对话时可选的控制项（不参与 JSON 序列化） */
export interface ChatOptions {
  /** 取消在途请求用的信号，不发给后端 */
  signal?: AbortSignal
}

/**
 * SSE 帧（POST /notebooks/{id}/chat/stream 的每一帧，形状见 backend/agent/events.py）。
 *
 * - stage：进度推进，stage 是稳定 id，label 是给人看的中文文案
 * - sources：检索来源，只随检索节点发一次
 * - token：增量正文，拼接顺序即最终答案
 * - done：收尾，带 conversation_id 与知识点/工具信息
 * - error：流打开之后出错只能走这里
 */
export type ChatStreamEvent = (
  | { type: 'stage'; stage: string; label: string; detail?: string }
  | { type: 'sources'; sources: ChatSource[] }
  | { type: 'token'; text: string }
  | {
      type: 'done'
      conversation_id: string
      knowledge_points: string[]
      selected_tools: string[]
      invalid_citations?: number[]
    }
  | { type: 'error'; message: string }
  | { type: 'tool_call'; name: string; arguments: Record<string, unknown> }
  | { type: 'tool_result'; name: string; ok: boolean; detail: string }
) &
  ChatStreamEventSeq

/** 传输层加的序号：seq 从 1 稠密递增，done 额外带 last_seq（总数）。 */
export type ChatStreamEventSeq = { seq?: number; last_seq?: number }
