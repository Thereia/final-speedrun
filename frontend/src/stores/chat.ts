import { ref } from 'vue'
import { defineStore } from 'pinia'
import { sendMessage } from '../api/chat'
import { useDocumentsStore } from './documents'
import type { ChatRequest, LearningPath, Message, MessageRole } from '../types'

/** 前端消息自增序号：与时间戳组合成稳定且唯一的列表 key */
let messageSeq = 0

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

/**
 * 聊天 Store：消息历史 + 会话 ID + 学习路径。
 *
 * 发送时从 documents store 读取 selectedIds 组装 document_ids，
 * 从自身读取 learning_path，拼成 ChatRequest 后调用后端。
 */
export const useChatStore = defineStore('chat', () => {
  const messages = ref<Message[]>([])
  /** null = 新会话；首次发送后由后端返回并固化为后续请求的 session_id */
  const sessionId = ref<string | null>(null)
  const learningPath = ref<LearningPath>('C')
  const isLoading = ref(false)
  const errorMessage = ref<string | null>(null)

  function setLearningPath(path: LearningPath): void {
    learningPath.value = path
  }

  /** 开启新会话：清空消息与 session_id */
  function reset(): void {
    messages.value = []
    sessionId.value = null
    errorMessage.value = null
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

    try {
      const request: ChatRequest = {
        session_id: sessionId.value ?? undefined,
        message: text,
        learning_path: learningPath.value,
        document_ids: documentsStore.hasSelection ? documentsStore.selectedIdList : undefined,
      }
      const response = await sendMessage(request)

      sessionId.value = response.session_id
      messages.value = [
        ...messages.value,
        createMessage('assistant', response.response, {
          knowledge_points: response.knowledge_points,
          selected_tools: response.selected_tools,
        }),
      ]
    } catch (error) {
      errorMessage.value = error instanceof Error ? error.message : '发送失败，请稍后重试'
    } finally {
      isLoading.value = false
    }
  }

  return {
    messages,
    sessionId,
    learningPath,
    isLoading,
    errorMessage,
    send,
    setLearningPath,
    reset,
  }
})
