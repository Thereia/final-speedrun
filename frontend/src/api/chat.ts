import http from './index'
import type { ChatOptions, ChatRequest, ChatResponse } from '../types'

/**
 * 发送一条对话消息。
 *
 * POST /api/chat/（保留尾斜杠，避免 FastAPI 307 重定向后 POST 请求体丢失）
 *
 * - document_ids 有值：Agent 只在选中文档内检索
 * - document_ids 为 undefined：全量检索（与后端 None 语义一致）
 */
export async function sendMessage(
  req: ChatRequest & ChatOptions,
): Promise<ChatResponse> {
  const { signal, ...body } = req
  const { data } = await http.post<ChatResponse>('/chat/', body, { signal })
  return data
}
