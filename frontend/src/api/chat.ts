import http, { ApiRequestError, handleAuthFailure, refreshAccessToken } from './index'
import type {
  ChatHistoryMessage,
  ChatOptions,
  ChatRequest,
  ChatSource,
  ChatStreamEvent,
  ConversationSummary,
  ConversationUpdate,
} from '../types'

/**
 * 对话 API：笔记本内的流式问答 + 历史会话读取。
 *
 * 契约来源：docs/adr-001-message-persistence.md 第六节。
 *
 * 流式部分不用 axios：axios 要等响应结束才交出 body，拿不到「边收边渲染」；
 * 这里用 fetch 的 ReadableStream 自己按空行切帧（帧契约见 backend/agent/events.py）。
 */

/** 流式对话的回调集合；调用方（chat store）只关心事件，不关心字节流 */
export interface ChatStreamHandlers {
  /** stage 是稳定 id（retrieve/...），label 是中文文案 */
  onStage?: (stage: string, label: string, detail?: string) => void
  onSources?: (sources: ChatSource[]) => void
  onToken?: (text: string) => void
  onDone?: (payload: {
    conversation_id: string
    knowledge_points: string[]
    selected_tools: string[]
    invalid_citations?: number[]
  }) => void
  onError?: (message: string) => void
  /** 序号有缺口或收尾总数对不上：回答可能不完整，调用方应标记为可重试 */
  onIncomplete?: () => void
  /** 模型决定调用某个工具（检索 / 讲解 / 类比…） */
  onToolCall?: (name: string, args: Record<string, unknown>) => void
  /** 工具执行完成（ok=false 表示失败降级） */
  onToolResult?: (name: string, ok: boolean, detail: string) => void
}

function streamUrl(notebookId: string): string {
  return `/api/notebooks/${encodeURIComponent(notebookId)}/chat/stream`
}

/** fetch 不经过 axios 拦截器，鉴权头要自己补 */
function authHeaders(): Record<string, string> {
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    Accept: 'text/event-stream',
  }
  if (typeof localStorage === 'undefined') {
    return headers
  }
  const token = localStorage.getItem('access_token')
  if (token) {
    headers.Authorization = `Bearer ${token}`
  }
  return headers
}

interface ErrorBody {
  detail?: string | Array<{ msg?: string }>
  code?: number
  message?: string
}

/** 解析流打开前的错误响应（与 axios 拦截器同样的两种 envelope） */
async function readErrorResponse(response: Response): Promise<ApiRequestError> {
  let body: ErrorBody | null = null
  try {
    body = (await response.json()) as ErrorBody
  } catch {
    body = null
  }

  const detail = body?.detail
  const detailMessage =
    typeof detail === 'string'
      ? detail
      : Array.isArray(detail) && typeof detail[0]?.msg === 'string'
        ? detail[0].msg
        : undefined
  const message =
    detailMessage ??
    (typeof body?.message === 'string' && body.message.trim().length > 0
      ? body.message
      : undefined) ??
    `请求失败（HTTP ${response.status}）`

  return new ApiRequestError(message, response.status, body)
}

/** 发起一次流式请求；鉴权头每次现取，续期后的新 token 才能带上 */
function openStream(
  notebookId: string,
  body: unknown,
  signal?: AbortSignal,
): Promise<Response> {
  return fetch(streamUrl(notebookId), {
    method: 'POST',
    headers: authHeaders(),
    body: JSON.stringify(body),
    signal,
  })
}

/** 一帧原文 → 事件对象；空帧与损坏帧返回 null（不让一帧坏数据打断整条流） */
export function parseSseFrame(rawFrame: string): ChatStreamEvent | null {
  const dataLines: string[] = []
  for (const line of rawFrame.split('\n')) {
    // 忽略 SSE 注释（以冒号开头）和其他字段（event:/id:/retry:），只认 data:
    if (line.startsWith('data:')) {
      dataLines.push(line.slice('data:'.length).replace(/^ /, ''))
    }
  }
  if (dataLines.length === 0) {
    return null
  }

  const payload = dataLines.join('\n').trim()
  if (payload.length === 0) {
    return null
  }

  try {
    const parsed = JSON.parse(payload) as { type?: unknown }
    if (typeof parsed.type !== 'string') {
      return null
    }
    return parsed as ChatStreamEvent
  } catch {
    return null
  }
}

/** 把一帧事件派发给对应回调；未知类型忽略（后端加帧时旧前端不会崩） */
function dispatch(event: ChatStreamEvent, handlers: ChatStreamHandlers): void {
  switch (event.type) {
    case 'stage':
      handlers.onStage?.(event.stage, event.label, event.detail)
      break
    case 'sources':
      handlers.onSources?.(event.sources ?? [])
      break
    case 'token':
      handlers.onToken?.(event.text ?? '')
      break
    case 'done':
      handlers.onDone?.({
        conversation_id: event.conversation_id,
        knowledge_points: event.knowledge_points ?? [],
        selected_tools: event.selected_tools ?? [],
        invalid_citations: event.invalid_citations ?? [],
      })
      break
    case 'error':
      handlers.onError?.(event.message ?? '对话失败')
      break
    case 'tool_call':
      handlers.onToolCall?.(event.name, event.arguments ?? {})
      break
    case 'tool_result':
      handlers.onToolResult?.(event.name, event.ok, event.detail)
      break
    default:
      break
  }
}

/**
 * 发起笔记本内的流式对话并逐帧回调，直到流结束。
 *
 * 流打开前的 401 会先续期再重放一次：这时后端还没开始生成，重放不会重复计费。
 * 流一旦打开，后面任何失败都直接抛给调用方、不再重试（重发会让用户被扣两次费）。
 *
 * 抛出：
 * - 流打开前的 HTTP 错误 → ApiRequestError（401/403/404 的文案可直接展示）
 * - 用户取消 → DOMException，name 为 'AbortError'
 * - 网络中断 → TypeError 等原始异常
 */
export async function streamNotebookChat(
  notebookId: string,
  req: ChatRequest & ChatOptions,
  handlers: ChatStreamHandlers = {},
): Promise<void> {
  const { signal, ...body } = req

  let response = await openStream(notebookId, body, signal)

  if (response.status === 401) {
    const accessToken = await refreshAccessToken()
    if (accessToken) {
      response = await openStream(notebookId, body, signal)
    }
  }

  if (!response.ok) {
    // 换不到票，或者换票后仍然 401：登录态确实失效了，与 axios 拦截器同一套收尾
    if (response.status === 401) {
      handleAuthFailure()
    }
    throw await readErrorResponse(response)
  }
  if (!response.body) {
    throw new ApiRequestError('流式响应缺少响应体，请稍后重试')
  }

  // 从这里起流已经打开：后续读取失败只向调用方抛出，绝不重放
  // （后端已开始生成，重放等于让用户为同一段回答付两次钱）
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''

  // 序号校验（ADR-002 §二.5）：seq 从 1 稠密递增，done.last_seq 是总数。
  // 缺口和总数对不上都说明中途丢过帧；正文看可能好好的，但也可能缺了一句。
  let expectedSeq = 1
  let lastSeq = 0
  let seqGap = false
  let sawError = false
  let doneLastSeq: number | null = null

  const observe = (event: ChatStreamEvent): void => {
    if (typeof event.seq === 'number') {
      if (event.seq !== expectedSeq) {
        seqGap = true
      }
      expectedSeq = event.seq + 1
      lastSeq = event.seq
    }
    if (event.type === 'error') {
      sawError = true
    }
    if (event.type === 'done' && typeof event.last_seq === 'number') {
      doneLastSeq = event.last_seq
    }
  }

  /** 从缓冲里切出所有完整帧（空行分隔，兼容 \r\n） */
  const flushFrames = (): void => {
    for (;;) {
      const match = /\r?\n\r?\n/.exec(buffer)
      if (!match) {
        return
      }
      const rawFrame = buffer.slice(0, match.index)
      buffer = buffer.slice(match.index + match[0].length)
      const event = parseSseFrame(rawFrame)
      if (event) {
        observe(event)
        dispatch(event, handlers)
      }
    }
  }

  for (;;) {
    const { done, value } = await reader.read()
    if (done) {
      break
    }
    buffer += decoder.decode(value, { stream: true })
    flushFrames()
  }

  // 收尾：冲掉解码器与缓冲里最后一帧（正常后端每帧都以空行结尾）
  buffer += decoder.decode()
  flushFrames()
  if (buffer.trim().length > 0) {
    const event = parseSseFrame(buffer)
    if (event) {
      observe(event)
      dispatch(event, handlers)
    }
  }

  // error 帧已经表达了失败，不再报「不完整」；否则才按序号判断。
  if (!sawError && (seqGap || (doneLastSeq !== null && doneLastSeq !== lastSeq))) {
    handlers.onIncomplete?.()
  }
}

/** GET /notebooks/{id}/conversations —— 笔记本内的历史会话 */
export async function listConversations(notebookId: string): Promise<ConversationSummary[]> {
  const { data } = await http.get<{ conversations: ConversationSummary[] }>(
    `/notebooks/${encodeURIComponent(notebookId)}/conversations`,
  )
  return data.conversations ?? []
}

/** GET /notebooks/{id}/conversations/{cid}/messages —— 某会话的全部消息 */
export async function loadConversationMessages(
  notebookId: string,
  conversationId: string,
): Promise<ChatHistoryMessage[]> {
  const { data } = await http.get<{ messages: ChatHistoryMessage[] }>(
    `/notebooks/${encodeURIComponent(notebookId)}/conversations/${encodeURIComponent(
      conversationId,
    )}/messages`,
  )
  return data.messages ?? []
}

/**
 * PATCH /notebooks/{id}/conversations/{cid} —— 重命名 / 置顶 / 归档。
 *
 * title / is_pinned / is_archived 至少给一个（后端空 PATCH 按 422 拒绝）；返回更新后的会话摘要。
 * 标题为空或超过 100 字同样 422，前端不需要自己截断，把后端的文案展示出来即可。
 */
export async function updateConversation(
  notebookId: string,
  conversationId: string,
  patch: ConversationUpdate,
): Promise<ConversationSummary> {
  const { data } = await http.patch<ConversationSummary>(
    `/notebooks/${encodeURIComponent(notebookId)}/conversations/${encodeURIComponent(
      conversationId,
    )}`,
    patch,
  )
  return data
}

/** DELETE /notebooks/{id}/conversations/{cid} —— 删除会话及其全部消息（204，无 body） */
export async function deleteConversation(
  notebookId: string,
  conversationId: string,
): Promise<void> {
  await http.delete(
    `/notebooks/${encodeURIComponent(notebookId)}/conversations/${encodeURIComponent(
      conversationId,
    )}`,
  )
}
