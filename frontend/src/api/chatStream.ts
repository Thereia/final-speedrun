import { ApiRequestError, AUTH_LOGOUT_EVENT } from './index'
import type { ChatOptions, ChatRequest, ChatSource, ChatStreamEvent } from '../types'

/**
 * SSE 客户端：POST /api/chat/stream 的逐帧消费者。
 *
 * 为什么不用 axios：浏览器端的 axios 只会在响应结束时把 body 交出来，
 * 拿不到「边收边解析」。fetch 的 response.body 是 ReadableStream，可以
 * 自己按空行切帧，token 一到就渲染。
 *
 * 帧契约（唯一出处：backend/agent/events.py）：
 *   data: {"type":"stage","stage":"retrieve","label":"检索文档"}
 *   data: {"type":"sources","sources":[...]}
 *   data: {"type":"token","text":"时间"}
 *   data: {"type":"done","session_id":"...","knowledge_points":[],"selected_tools":[]}
 *   data: {"type":"error","message":"..."}
 *
 * 每帧以空行分隔，故解析方式为：缓冲 → 找空行 → 取其中的 data: 行 → JSON.parse。
 */

/** 流式对话的回调集合；调用方（chat store）只关心事件，不关心字节流 */
export interface ChatStreamHandlers {
  /** stage 是稳定 id（load_context/retrieve/...），label 是中文文案 */
  onStage?: (stage: string, label: string) => void
  onSources?: (sources: ChatSource[]) => void
  onToken?: (text: string) => void
  onDone?: (payload: {
    session_id: string
    knowledge_points: string[]
    selected_tools: string[]
  }) => void
  onError?: (message: string) => void
}

const STREAM_URL = '/api/chat/stream'

/** 从 localStorage 取 JWT：fetch 不经过 axios 拦截器，鉴权头要自己补 */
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

/** 401 与 axios 拦截器保持一致：清本地登录态并广播，App.vue 切回登录页 */
function handleUnauthorized(): void {
  if (typeof localStorage !== 'undefined') {
    localStorage.removeItem('access_token')
    localStorage.removeItem('refresh_token')
    localStorage.removeItem('username')
  }
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent(AUTH_LOGOUT_EVENT))
  }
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
      handlers.onStage?.(event.stage, event.label)
      break
    case 'sources':
      handlers.onSources?.(event.sources ?? [])
      break
    case 'token':
      handlers.onToken?.(event.text ?? '')
      break
    case 'done':
      handlers.onDone?.({
        session_id: event.session_id,
        knowledge_points: event.knowledge_points ?? [],
        selected_tools: event.selected_tools ?? [],
      })
      break
    case 'error':
      handlers.onError?.(event.message ?? '对话失败')
      break
    default:
      break
  }
}

/**
 * 发起流式对话并逐帧回调，直到流结束。
 *
 * 抛出：
 * - 流打开前的 HTTP 错误 → ApiRequestError（401/403/500 的文案可直接展示）
 * - 用户取消 → DOMException，name 为 'AbortError'
 * - 网络中断 → TypeError 等原始异常
 */
export async function streamChat(
  req: ChatRequest & ChatOptions,
  handlers: ChatStreamHandlers = {},
): Promise<void> {
  const { signal, ...body } = req

  const response = await fetch(STREAM_URL, {
    method: 'POST',
    headers: authHeaders(),
    body: JSON.stringify(body),
    signal,
  })

  if (!response.ok) {
    if (response.status === 401) {
      handleUnauthorized()
    }
    throw await readErrorResponse(response)
  }
  if (!response.body) {
    throw new ApiRequestError('流式响应缺少响应体，请稍后重试')
  }

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''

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
      dispatch(event, handlers)
    }
  }
}
