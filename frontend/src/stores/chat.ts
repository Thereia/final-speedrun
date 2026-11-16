import { onScopeDispose, ref } from 'vue'
import { defineStore } from 'pinia'
import { sendMessage } from '../api/chat'
import { useDocumentsStore } from './documents'
import type { ChatOptions, ChatRequest, LearningPath, Message, MessageRole } from '../types'

/** 前端消息自增序号：与时间戳组合成稳定且唯一的列表 key */
let messageSeq = 0

/** session_id 的本地存储键：刷新页面后要能续上同一会话 */
const SESSION_KEY = 'chat_session_id'

function createMessage(
  role: MessageRole,
  content: string,
  extra?: Pick<Message, 'knowledge_points' | 'selected_tools'>,
): Message {
  messageSeq += 1
  return {
    id: `msg-${Date.now()}-${messageSeq}`,
    role,
    content,
    timestamp: new Date().toISOString(),
    ...extra,
  }
}

/** 请求被用户主动取消时 axios 抛的错误名 */
function isCancelled(error: unknown): boolean {
  if (!(error instanceof Error)) return false
  return error.name === 'CanceledError' || error.name === 'AbortError'
}

/**
 * 聊天 Store：消息历史 + 会话 ID + 学习路径。
 *
 * 发送时从 documents store 读取 selectedIds 组装 document_ids，
 * 从自身读取 learning_path，拼成 ChatRequest 后调用后端。
 *
 * 后端一次调用要跑 5~6 次串行 LLM，实测 50 秒上下，所以这里必须提供：
 * - elapsedSeconds：让用户看见「已经等了多久」，而不是干等三个点
 * - cancel()：随时放弃，不必刷新页面（刷新会丢掉整个对话）
 * - session_id 持久化：刷新后还能接上同一会话
 */
export const useChatStore = defineStore('chat', () => {
  const messages = ref<Message[]>([])
  /** null = 新会话；首次发送后由后端返回并固化为后续请求的 session_id */
  const sessionId = ref<string | null>(localStorage.getItem(SESSION_KEY))
  const learningPath = ref<LearningPath>('C')
  const isLoading = ref(false)
  const errorMessage = ref<string | null>(null)
  /** 本次请求是否被用户主动取消（区别于失败） */
  const cancelled = ref(false)
  /** 本次请求已等待的秒数 */
  const elapsedSeconds = ref(0)

  let controller: AbortController | null = null
  let timer: ReturnType<typeof setInterval> | null = null

  function stopTimer(): void {
    if (timer !== null) {
      clearInterval(timer)
      timer = null
    }
  }

  function persistSession(id: string | null): void {
    if (id) {
      localStorage.setItem(SESSION_KEY, id)
    } else {
      localStorage.removeItem(SESSION_KEY)
    }
  }

  function setLearningPath(path: LearningPath): void {
    learningPath.value = path
  }

  /** 放弃当前请求。用户主动操作，不算错误。 */
  function cancel(): void {
    if (!controller) return
    cancelled.value = true
    controller.abort()
  }

  /** 开启新会话：清空消息与 session_id */
  function reset(): void {
    cancel()
    messages.value = []
    sessionId.value = null
    persistSession(null)
    errorMessage.value = null
    cancelled.value = false
    elapsedSeconds.value = 0
  }

  /**
   * 发送一条消息。
   *
   * document_ids 组装规则：
   * - 有勾选 → 传选中 ID 数组（Agent 只在选中文档内检索）
   * - 无勾选 → undefined，JSON 序列化时不出现该字段，等价于后端 None（全量检索）
   */
  async function send(content: string): Promise<void> {
    const text = content.trim()
    if (text.length === 0 || isLoading.value) {
      return
    }

    const documentsStore = useDocumentsStore()

    messages.value = [...messages.value, createMessage('user', text)]
    isLoading.value = true
    errorMessage.value = null
    cancelled.value = false
    elapsedSeconds.value = 0

    controller = new AbortController()
    const startedAt = Date.now()
    stopTimer()
    timer = setInterval(() => {
      elapsedSeconds.value = Math.floor((Date.now() - startedAt) / 1000)
    }, 1000)

    try {
      const request: ChatRequest & ChatOptions = {
        session_id: sessionId.value ?? undefined,
        message: text,
        learning_path: learningPath.value,
        document_ids: documentsStore.hasSelection ? documentsStore.selectedIdList : undefined,
        signal: controller.signal,
      }
      const response = await sendMessage(request)

      sessionId.value = response.session_id
      persistSession(response.session_id)
      messages.value = [
        ...messages.value,
        createMessage('assistant', response.response, {
          knowledge_points: response.knowledge_points,
          selected_tools: response.selected_tools,
        }),
      ]
    } catch (error) {
      if (isCancelled(error) || cancelled.value) {
        // 用户主动取消：明确告知，而不是伪装成失败
        cancelled.value = true
        errorMessage.value = null
      } else {
        errorMessage.value = error instanceof Error ? error.message : '发送失败，请稍后重试'
      }
    } finally {
      stopTimer()
      controller = null
      isLoading.value = false
    }
  }

  // 组件卸载时别留下定时器和在途请求
  onScopeDispose(() => {
    stopTimer()
    controller?.abort()
  })

  return {
    messages,
    sessionId,
    learningPath,
    isLoading,
    errorMessage,
    cancelled,
    elapsedSeconds,
    send,
    cancel,
    setLearningPath,
    reset,
  }
})
