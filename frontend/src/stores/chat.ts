import { computed, onScopeDispose, ref } from 'vue'
import { defineStore } from 'pinia'
import { streamChat } from '../api/chatStream'
import { useDocumentsStore } from './documents'
import type {
  ChatOptions,
  ChatRequest,
  ChatSource,
  LearningPath,
  Message,
  MessageRole,
} from '../types'

/** 前端消息自增序号：与时间戳组合成稳定且唯一的列表 key */
let messageSeq = 0

/** session_id 的本地存储键：刷新页面后要能续上同一会话 */
const SESSION_KEY = 'chat_session_id'

function createMessage(
  role: MessageRole,
  content: string,
  extra?: Partial<Pick<Message, 'knowledge_points' | 'selected_tools' | 'streaming'>>,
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

/** 请求被用户主动取消时抛出的错误名（fetch abort / axios cancel 都认） */
function isCancelled(error: unknown): boolean {
  if (!(error instanceof Error)) return false
  return error.name === 'CanceledError' || error.name === 'AbortError'
}

/**
 * 聊天 Store：消息历史 + 流式状态 + 会话 ID + 学习路径。
 *
 * 发送走 POST /api/chat/stream（SSE，见 api/chatStream.ts）：
 * - 一发出就插入一条空的 assistant 消息，token 帧到达即追加，用户看见逐字生成
 * - stage 帧驱动等待区显示「正在检索文档」这类阶段文案
 * - sources 帧挂到这条 assistant 消息上，渲染成可折叠的「参考来源」
 * - done 帧写入 session_id（持久化）与 knowledge_points
 *
 * 仍然保留：elapsedSeconds（等待时长）、cancel()（随时放弃）、session_id 持久化。
 * 流式中断时已渲染内容不清空，只标记 interrupted 并提示可重试。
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
  /** 流式中途断开（不是用户取消、也不是后端 error 帧）：内容已保留，可重试 */
  const interrupted = ref(false)
  /** 当前阶段：stage 是稳定 id，label 是中文文案（显示用 label） */
  const currentStage = ref<{ id: string; label: string } | null>(null)
  /** 本次请求已等待的秒数 */
  const elapsedSeconds = ref(0)

  const stageLabel = computed<string | null>(() => currentStage.value?.label ?? null)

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

  /** 只改指定 id 的消息，其余引用保持不变（减少整列表重渲染） */
  function patchMessage(id: string, patch: Partial<Message>): void {
    messages.value = messages.value.map((message) =>
      message.id === id ? { ...message, ...patch } : message,
    )
  }

  function appendToken(id: string, text: string): void {
    messages.value = messages.value.map((message) =>
      message.id === id ? { ...message, content: message.content + text } : message,
    )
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
    interrupted.value = false
    currentStage.value = null
    elapsedSeconds.value = 0
  }

  /**
   * 发送一条消息并以流式方式接收回答。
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
    const assistantMessage = createMessage('assistant', '', { streaming: true })

    messages.value = [...messages.value, createMessage('user', text), assistantMessage]
    isLoading.value = true
    errorMessage.value = null
    cancelled.value = false
    interrupted.value = false
    currentStage.value = null
    elapsedSeconds.value = 0

    controller = new AbortController()
    const assistantId = assistantMessage.id
    const startedAt = Date.now()
    stopTimer()
    timer = setInterval(() => {
      elapsedSeconds.value = Math.floor((Date.now() - startedAt) / 1000)
    }, 1000)

    /** done 或 error 帧到达即视为按契约收尾（用于识别静默断流） */
    let sawTerminalFrame = false

    const applySources = (sources: ChatSource[]): void => {
      patchMessage(assistantId, { sources })
    }

    try {
      const request: ChatRequest & ChatOptions = {
        session_id: sessionId.value ?? undefined,
        message: text,
        learning_path: learningPath.value,
        document_ids: documentsStore.hasSelection ? documentsStore.selectedIdList : undefined,
        signal: controller.signal,
      }

      await streamChat(request, {
        onStage: (stage, label) => {
          currentStage.value = { id: stage, label }
        },
        onSources: (sources) => {
          applySources(sources)
        },
        onToken: (chunk) => {
          appendToken(assistantId, chunk)
        },
        onDone: (payload) => {
          sawTerminalFrame = true
          sessionId.value = payload.session_id
          persistSession(payload.session_id)
          patchMessage(assistantId, {
            knowledge_points: payload.knowledge_points,
            selected_tools: payload.selected_tools,
          })
        },
        onError: (message) => {
          sawTerminalFrame = true
          errorMessage.value = message
        },
      })

      // 流正常关闭但没收到 done：多半是连接被中途掐断
      if (!sawTerminalFrame) {
        interrupted.value = true
        errorMessage.value = '连接中断，回答可能不完整，可重试'
      }
    } catch (error) {
      if (isCancelled(error) || cancelled.value) {
        // 用户主动取消：明确告知，而不是伪装成失败
        cancelled.value = true
        errorMessage.value = null
      } else {
        // 网络/解析异常：已收到的 token 留在消息里，不清空
        interrupted.value = true
        errorMessage.value =
          error instanceof Error ? error.message : '回答生成中断，已保留已生成内容，请重试'
      }
    } finally {
      stopTimer()
      controller = null
      isLoading.value = false
      currentStage.value = null
      patchMessage(assistantId, { streaming: false })

      // 一个字都没收到的占位气泡没有信息量，去掉；有内容或来源则保留
      messages.value = messages.value.filter(
        (message) =>
          message.id !== assistantId ||
          message.content.length > 0 ||
          (message.sources?.length ?? 0) > 0,
      )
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
    interrupted,
    currentStage,
    stageLabel,
    elapsedSeconds,
    send,
    cancel,
    setLearningPath,
    reset,
  }
})
