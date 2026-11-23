import { computed, onScopeDispose, ref } from 'vue'
import { defineStore } from 'pinia'
import {
  deleteConversation as apiDeleteConversation,
  listConversations,
  loadConversationMessages,
  streamNotebookChat,
  updateConversation as apiUpdateConversation,
} from '../api/chat'
import type {
  ChatHistoryMessage,
  ChatOptions,
  ChatRequest,
  ChatSource,
  ConversationSummary,
  LearningPath,
  Message,
  MessageRole,
} from '../types'

/** 前端消息自增序号：与时间戳组合成稳定且唯一的列表 key */
let messageSeq = 0

/** 每个笔记本单独记「上次打开的会话」，刷新后能回到同一会话 */
const CONVERSATION_KEY_PREFIX = 'chat_conversation_id:'

/** 会话已不存在（被删 / 被别处删掉）时的统一提示 */
const CONVERSATION_GONE = '会话已不存在'

function conversationStorageKey(notebookId: string): string {
  return `${CONVERSATION_KEY_PREFIX}${notebookId}`
}

/**
 * 本地列表按后端的排序口径排：置顶优先，其次最近消息倒序（NULL 排最后），最后按创建时间倒序。
 * 置顶 / 取消置顶 / 重命名之后就靠它把顺序立刻摆正，不必等下一次刷新。
 */
function sortConversations(list: ConversationSummary[]): ConversationSummary[] {
  const timeValue = (iso: string | null): number => {
    if (!iso) {
      return Number.NEGATIVE_INFINITY
    }
    const value = Date.parse(iso)
    return Number.isNaN(value) ? Number.NEGATIVE_INFINITY : value
  }
  return [...list].sort((a, b) => {
    if (a.is_pinned !== b.is_pinned) {
      return a.is_pinned ? -1 : 1
    }
    const lastA = timeValue(a.last_message_at)
    const lastB = timeValue(b.last_message_at)
    if (lastA !== lastB) {
      return lastB > lastA ? 1 : -1
    }
    const createdA = timeValue(a.created_at)
    const createdB = timeValue(b.created_at)
    if (createdA !== createdB) {
      return createdB > createdA ? 1 : -1
    }
    return 0
  })
}

/** 接口错误里的 HTTP 状态码（axios 拦截器已把失败收敛成 ApiRequestError） */
function statusOf(error: unknown): number | undefined {
  if (typeof error !== 'object' || error === null) {
    return undefined
  }
  return (error as { status?: number }).status
}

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

function messageOf(error: unknown, fallback: string): string {
  return error instanceof Error && error.message ? error.message : fallback
}

/**
 * 聊天 Store：笔记本内的消息历史 + 会话列表 + 流式状态。
 *
 * 一轮问答走 POST /notebooks/{id}/chat/stream：
 * - 一发出就插入一条空的 assistant 消息，token 帧到达即追加
 * - stage 帧驱动等待区显示「正在检索文档」这类阶段文案
 * - sources 帧挂到 assistant 消息上，渲染成可折叠的「参考来源」
 * - done 帧写入 conversation_id（按笔记本持久化）与 knowledge_points
 *
 * 刷新恢复：App 记住当前笔记本，本 store 记住每个笔记本上次的会话，
 * 进入工作区时拉会话列表 + 该会话的历史消息。
 */
export const useChatStore = defineStore('chat', () => {
  /** 当前笔记本；null = 还没进入工作区 */
  const notebookId = ref<string | null>(null)
  const messages = ref<Message[]>([])
  /** 当前笔记本的历史会话列表 */
  const conversations = ref<ConversationSummary[]>([])
  /** 当前会话；null = 新会话（尚未产生 conversation_id） */
  const activeConversationId = ref<string | null>(null)
  const learningPath = ref<LearningPath>('C')

  const isLoading = ref(false)
  const isLoadingConversations = ref(false)
  const isLoadingHistory = ref(false)
  const errorMessage = ref<string | null>(null)
  /** 本次请求是否被用户主动取消（区别于失败） */
  const cancelled = ref(false)
  /** 流式中途断开（不是用户取消、也不是后端 error 帧）：内容已保留，可重试 */
  const interrupted = ref(false)
  /** 帧序号有缺口 / 总数对不上：回答可能少了一句，但生成本身已完成 */
  const incomplete = ref(false)
  /** 当前阶段：stage 是稳定 id，label 是中文文案（显示用 label） */
  const currentStage = ref<{ id: string; label: string } | null>(null)
  /** 本次请求已等待的秒数 */
  const elapsedSeconds = ref(0)

  const stageLabel = computed<string | null>(() => currentStage.value?.label ?? null)
  const hasMessages = computed<boolean>(() => messages.value.length > 0)
  const currentConversation = computed<ConversationSummary | null>(
    () =>
      conversations.value.find(
        (conversation) => conversation.conversation_id === activeConversationId.value,
      ) ?? null,
  )

  let controller: AbortController | null = null
  let timer: ReturnType<typeof setInterval> | null = null
  /**
   * 会话代次：新建会话 / 切换会话 / 切换笔记本都会 +1。
   * 在途请求的回调发现代次变了就丢弃，避免把上一会话的 token 写进新会话。
   */
  let generation = 0

  function stopTimer(): void {
    if (timer !== null) {
      clearInterval(timer)
      timer = null
    }
  }

  function persistConversation(id: string | null): void {
    const notebook = notebookId.value
    if (!notebook || typeof localStorage === 'undefined') {
      return
    }
    const key = conversationStorageKey(notebook)
    if (id) {
      localStorage.setItem(key, id)
    } else {
      localStorage.removeItem(key)
    }
  }

  function storedConversation(notebook: string): string | null {
    if (typeof localStorage === 'undefined') {
      return null
    }
    return localStorage.getItem(conversationStorageKey(notebook))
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

  /** 后端历史消息 → 前端消息列表 */
  function toMessages(history: ChatHistoryMessage[]): Message[] {
    return history.map((item, index) => ({
      id: `history-${index}-${item.created_at}`,
      role: item.role,
      content: item.content,
      sources: item.sources ?? undefined,
      stages: item.stages ?? undefined,
      // 旧消息没有这一列（null）：空数组与 undefined 都不渲染「工具」那一行
      selected_tools: item.selected_tools?.length ? item.selected_tools : undefined,
      timestamp: item.created_at,
    }))
  }

  /** 第 404 种失败：会话已被删掉，从列表移除并把当前会话切回「新会话」 */
  function dropConversation(conversationId: string, message: string | null): void {
    conversations.value = conversations.value.filter(
      (item) => item.conversation_id !== conversationId,
    )
    if (activeConversationId.value === conversationId) {
      forgetActiveConversation()
    }
    if (message) {
      errorMessage.value = message
    }
  }

  /** 把列表里的某一项换成后端返回的最新值，并按后端口径重排 */
  function replaceConversation(updated: ConversationSummary): void {
    conversations.value = sortConversations(
      conversations.value.map((item) =>
        item.conversation_id === updated.conversation_id ? updated : item,
      ),
    )
  }

  /** 丢掉当前会话的本地状态（新对话 / 当前会话被删）：消息、指针、在途请求一起清 */
  function forgetActiveConversation(): void {
    generation += 1
    controller?.abort()
    controller = null
    stopTimer()
    isLoading.value = false
    messages.value = []
    activeConversationId.value = null
    persistConversation(null)
    cancelled.value = false
    interrupted.value = false
    incomplete.value = false
    currentStage.value = null
    elapsedSeconds.value = 0
  }

  /**
   * 重命名会话：成功后只更新这一项，不重新拉整个列表。
   *
   * 失败文案用后端 envelope 的 message（例如「会话标题不能为空」）；
   * 404 说明会话已被删，按「已不存在」处理并从列表移除，而不是整页报错。
   */
  async function renameConversation(conversationId: string, title: string): Promise<boolean> {
    const notebook = notebookId.value
    if (!notebook) {
      return false
    }
    errorMessage.value = null
    try {
      const updated = await apiUpdateConversation(notebook, conversationId, { title })
      if (notebookId.value !== notebook) {
        return false
      }
      replaceConversation(updated)
      return true
    } catch (error) {
      if (notebookId.value !== notebook) {
        return false
      }
      if (statusOf(error) === 404) {
        dropConversation(conversationId, CONVERSATION_GONE)
        return false
      }
      errorMessage.value = messageOf(error, '重命名会话失败')
      return false
    }
  }

  /** 置顶 / 取消置顶：按后端排序口径重排本地列表，顺序立刻正确 */
  async function pinConversation(conversationId: string, isPinned: boolean): Promise<boolean> {
    const notebook = notebookId.value
    if (!notebook) {
      return false
    }
    errorMessage.value = null
    try {
      const updated = await apiUpdateConversation(notebook, conversationId, {
        is_pinned: isPinned,
      })
      if (notebookId.value !== notebook) {
        return false
      }
      replaceConversation(updated)
      return true
    } catch (error) {
      if (notebookId.value !== notebook) {
        return false
      }
      if (statusOf(error) === 404) {
        dropConversation(conversationId, CONVERSATION_GONE)
        return false
      }
      errorMessage.value = messageOf(error, isPinned ? '置顶会话失败' : '取消置顶失败')
      return false
    }
  }

  /**
   * 归档 / 取消归档：只换列表里的这一项，不切当前会话。
   *
   * 归档不会清掉置顶或标题，分组与顺序都由列表组件按最新值渲染；
   * 404 说明会话已被删，按「已不存在」处理并从列表移除。
   */
  async function archiveConversation(
    conversationId: string,
    isArchived: boolean,
  ): Promise<boolean> {
    const notebook = notebookId.value
    if (!notebook) {
      return false
    }
    errorMessage.value = null
    try {
      const updated = await apiUpdateConversation(notebook, conversationId, {
        is_archived: isArchived,
      })
      if (notebookId.value !== notebook) {
        return false
      }
      replaceConversation(updated)
      return true
    } catch (error) {
      if (notebookId.value !== notebook) {
        return false
      }
      if (statusOf(error) === 404) {
        dropConversation(conversationId, CONVERSATION_GONE)
        return false
      }
      errorMessage.value = messageOf(error, isArchived ? '归档会话失败' : '取消归档失败')
      return false
    }
  }

  /** 删除会话：成功即从列表移除；第二次删（404）同样移除并提示「会话已不存在」 */
  async function removeConversation(conversationId: string): Promise<boolean> {
    const notebook = notebookId.value
    if (!notebook) {
      return false
    }
    errorMessage.value = null
    try {
      await apiDeleteConversation(notebook, conversationId)
      if (notebookId.value !== notebook) {
        return false
      }
      dropConversation(conversationId, null)
      return true
    } catch (error) {
      if (notebookId.value !== notebook) {
        return false
      }
      if (statusOf(error) === 404) {
        dropConversation(conversationId, CONVERSATION_GONE)
        return false
      }
      errorMessage.value = messageOf(error, '删除会话失败')
      return false
    }
  }

  /** 拉取当前笔记本的会话列表；拉取失败返回 false（调用方不要据此清本地指针） */
  async function loadConversations(): Promise<boolean> {
    const notebook = notebookId.value
    if (!notebook) {
      return false
    }
    isLoadingConversations.value = true
    try {
      const list = await listConversations(notebook)
      if (notebookId.value === notebook) {
        conversations.value = list
      }
      return true
    } catch (error) {
      if (notebookId.value === notebook) {
        errorMessage.value = messageOf(error, '会话列表加载失败')
      }
      return false
    } finally {
      if (notebookId.value === notebook) {
        isLoadingConversations.value = false
      }
    }
  }

  /** 点历史会话：加载该会话的全部消息，之后可继续追问 */
  async function selectConversation(conversationId: string): Promise<void> {
    const notebook = notebookId.value
    if (!notebook) {
      return
    }
    cancel()
    generation += 1
    isLoadingHistory.value = true
    errorMessage.value = null
    cancelled.value = false
    interrupted.value = false
    incomplete.value = false
    try {
      const history = await loadConversationMessages(notebook, conversationId)
      if (notebookId.value !== notebook) {
        return
      }
      messages.value = toMessages(history)
      activeConversationId.value = conversationId
      persistConversation(conversationId)
    } catch (error) {
      if (notebookId.value === notebook) {
        errorMessage.value = messageOf(error, '历史消息加载失败')
      }
    } finally {
      if (notebookId.value === notebook) {
        isLoadingHistory.value = false
      }
    }
  }

  /**
   * 进入工作区时调用：切到该笔记本并恢复上次的会话与消息。
   *
   * 同一个笔记本内重复调用（例如从列表返回）不会清空已有消息。
   */
  async function loadForNotebook(nextNotebookId: string): Promise<void> {
    if (notebookId.value !== nextNotebookId) {
      generation += 1
      stopTimer()
      controller?.abort()
      controller = null
      notebookId.value = nextNotebookId
      messages.value = []
      conversations.value = []
      activeConversationId.value = null
      errorMessage.value = null
      cancelled.value = false
      interrupted.value = false
    incomplete.value = false
      currentStage.value = null
      elapsedSeconds.value = 0
      isLoading.value = false
    }

    const loaded = await loadConversations()
    if (!loaded || notebookId.value !== nextNotebookId) {
      return
    }

    const stored = storedConversation(nextNotebookId)
    if (!stored) {
      return
    }
    const exists = conversations.value.some(
      (conversation) => conversation.conversation_id === stored,
    )
    if (!exists) {
      // 会话已被删（或列表还没回来）：清掉本地指针，避免反复请求 404
      if (notebookId.value === nextNotebookId) {
        persistConversation(null)
        if (activeConversationId.value === stored) {
          activeConversationId.value = null
          messages.value = []
        }
      }
      return
    }
    if (activeConversationId.value !== stored) {
      await selectConversation(stored)
    }
  }

  /** 开启新会话：清空消息与当前会话，但保留会话列表 */
  function startNewConversation(): void {
    forgetActiveConversation()
    errorMessage.value = null
  }

  /** 兼容旧调用名：等价于开启新会话 */
  function reset(): void {
    startNewConversation()
  }

  /**
   * 跑一轮流式回答（发送与重新生成共用）。
   *
   * - 只负责「把一次请求跑完并把帧写进指定消息」，增删消息由调用方决定
   * - 取消 / 失败时调用 restore 把消息还原（重新生成必须把旧回答放回去，
   *   否则界面上留一个半截的新回答，刷新后与库里对不上）
   */
  async function runStream(run: {
    assistantId: string
    question: string
    regenerate?: boolean
    /** 取消 / 失败时还原这条消息（重新生成用）；不传则按「发送」处理 */
    restore?: () => void
  }): Promise<void> {
    const notebook = notebookId.value
    if (notebook === null) {
      errorMessage.value = '请先打开一个笔记本'
      return
    }

    const attempt = generation
    isLoading.value = true
    errorMessage.value = null
    cancelled.value = false
    interrupted.value = false
    incomplete.value = false
    currentStage.value = null
    elapsedSeconds.value = 0

    controller = new AbortController()
    const { assistantId } = run
    const startedAt = Date.now()
    stopTimer()
    timer = setInterval(() => {
      elapsedSeconds.value = Math.floor((Date.now() - startedAt) / 1000)
    }, 1000)

    /** done 或 error 帧到达即视为按契约收尾（用于识别静默断流） */
    let sawTerminalFrame = false
    const isCurrent = (): boolean => generation === attempt

    try {
      const request: ChatRequest & ChatOptions = {
        message: run.question,
        learning_path: learningPath.value,
        conversation_id: activeConversationId.value ?? undefined,
        // 只有重新生成才带这个字段，普通发送的请求体保持原样
        ...(run.regenerate ? { regenerate: true } : {}),
        signal: controller.signal,
      }

    const TOOL_LABELS: Record<string, string> = {
      search_evidence: '检索',
      knowledge_explainer: '讲解',
      analogy_generator: '类比',
      comparison_generator: '对比',
      exam_point_analyzer: '考点分析',
    }

    function toolLabel(name: string): string {
      return TOOL_LABELS[name] ?? name
    }

    function appendStage(assistantId: string, text: string): void {
      const target = messages.value.find((m) => m.id === assistantId)
      const done = target?.stages ?? []
      if (!done.includes(text)) {
        patchMessage(assistantId, { stages: [...done, text] })
      }
    }

      await streamNotebookChat(notebook, request, {
        onStage: (stage, label, detail) => {
          if (!isCurrent()) return
          currentStage.value = { id: stage, label }
          // 累积到该条消息，回答结束后仍能看到走过哪些阶段；
          // 有真实数据（检索到几段、选了几个工具）就一起记，与后端落库格式保持一致
          const text = detail ? `${label} · ${detail}` : label
          const target = messages.value.find((m) => m.id === assistantId)
          const done = target?.stages ?? []
          if (!done.includes(text)) {
            patchMessage(assistantId, { stages: [...done, text] })
          }
        },
        onSources: (sources: ChatSource[]) => {
          if (!isCurrent()) return
          patchMessage(assistantId, { sources })
        },
        onToolCall: (name: string) => {
          if (!isCurrent()) return
          // 工具调用也进「本轮流程」：用户能看到模型在检索 / 换讲法，而不是干等
          appendStage(assistantId, `调用 ${toolLabel(name)}`)
        },
        onToolResult: (name: string, ok: boolean, detail: string) => {
          if (!isCurrent()) return
          appendStage(assistantId, `${toolLabel(name)}${ok ? '完成' : '失败'} · ${detail}`)
        },
        onToken: (chunk) => {
          if (!isCurrent()) return
          appendToken(assistantId, chunk)
        },
        onDone: (payload) => {
          if (!isCurrent()) return
          sawTerminalFrame = true
          activeConversationId.value = payload.conversation_id
          persistConversation(payload.conversation_id)
          patchMessage(assistantId, {
            knowledge_points: payload.knowledge_points,
            selected_tools: payload.selected_tools,
            invalidCitations: payload.invalid_citations ?? [],
          })
          // 新会话第一次 done 后刷新列表，标题/条数才能出现；
          // 重新生成也会走到这里，last_message_at 变了顺序可能跟着变
          void loadConversations()
        },
        onError: (message) => {
          if (!isCurrent()) return
          sawTerminalFrame = true
          errorMessage.value = message
        },
        onIncomplete: () => {
          // 序号有缺口 / 总数对不上：正文可能缺一句。不复用 interrupted——
          // 生成本身已完成，重新生成时不该把界面还原成旧回答。
          if (!isCurrent()) return
          sawTerminalFrame = true
          incomplete.value = true
          errorMessage.value = '回答可能不完整，可重试'
        },
      })

      // 流正常关闭但没收到 done：多半是连接被中途掐断
      if (isCurrent() && !sawTerminalFrame) {
        interrupted.value = true
        errorMessage.value = '连接中断，回答可能不完整，可重试'
      }
    } catch (error) {
      if (isCurrent()) {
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
      }
    } finally {
      stopTimer()
      controller = null
      if (isCurrent()) {
        isLoading.value = false
        currentStage.value = null

        // 不完整（incomplete）不在还原条件里：库里已经是新回答，界面跟着库走
        if (
          run.restore &&
          (cancelled.value ||
            interrupted.value ||
            (errorMessage.value !== null && !incomplete.value))
        ) {
          // 重新生成没跑完：后端语义是旧回答原样保留，这里也要还原成旧回答
          run.restore()
        } else {
          patchMessage(assistantId, { streaming: false })
        }

        if (!run.restore) {
          // 发送路径：一个字都没收到的占位气泡没有信息量，去掉；有内容或来源则保留
          messages.value = messages.value.filter(
            (message) =>
              message.id !== assistantId ||
              message.content.length > 0 ||
              (message.sources?.length ?? 0) > 0,
          )
        }
      }
    }
  }

  /**
   * 发送一条消息并以流式方式接收回答。
   *
   * 当前会话有 conversation_id 就带上去（后端校验归属并续上上下文），
   * 没有就由后端新建会话，done 帧返回新的 conversation_id。
   */
  async function send(content: string): Promise<void> {
    const text = content.trim()
    if (notebookId.value === null) {
      errorMessage.value = '请先打开一个笔记本'
      return
    }
    if (text.length === 0 || isLoading.value) {
      return
    }

    const assistantMessage = createMessage('assistant', '', { streaming: true })
    messages.value = [...messages.value, createMessage('user', text), assistantMessage]

    await runStream({ assistantId: assistantMessage.id, question: text })
  }

  /**
   * 重新生成末尾那条回答。
   *
   * 不新增用户气泡：提问取最后一条用户消息，后端忽略请求里的 message、
   * 从库里重跑并原地替换末尾回答。取消 / 失败时把旧回答（正文、知识点、
   * 工具、来源、阶段）完整还原成调用前的样子。
   */
  async function regenerate(): Promise<void> {
    if (!activeConversationId.value || isLoading.value) {
      return
    }
    const last = messages.value[messages.value.length - 1]
    if (!last || last.role !== 'assistant') {
      return
    }
    const question = messages.value
      .slice()
      .reverse()
      .find((message) => message.role === 'user')
      ?.content.trim()
    if (!question) {
      // 后端 message 仍是必填（min_length=1），没有提问就没法重跑
      return
    }

    const snapshot: Partial<Message> = {
      content: last.content,
      knowledge_points: last.knowledge_points,
      selected_tools: last.selected_tools,
      sources: last.sources,
      stages: last.stages,
    }
    const restore = (): void => {
      patchMessage(last.id, { ...snapshot, streaming: false })
    }

    // 同一口气泡清空重跑：不新增助手气泡，也不新增用户气泡
    patchMessage(last.id, {
      content: '',
      streaming: true,
      knowledge_points: undefined,
      selected_tools: undefined,
      sources: undefined,
      stages: undefined,
    })

    await runStream({
      assistantId: last.id,
      question,
      regenerate: true,
      restore,
    })
  }

  /** 末尾那条助手消息能否重新生成：有会话、不在流式中、末尾是助手消息 */
  const canRegenerate = computed<boolean>(() => {
    if (isLoading.value || !activeConversationId.value) {
      return false
    }
    const last = messages.value[messages.value.length - 1]
    return Boolean(last && last.role === 'assistant' && !last.streaming)
  })

  // 组件卸载时别留下定时器和在途请求（页面刷新时浏览器会自行中断）
  onScopeDispose(() => {
    stopTimer()
    controller?.abort()
  })

  return {
    notebookId,
    messages,
    conversations,
    activeConversationId,
    currentConversation,
    learningPath,
    isLoading,
    isLoadingConversations,
    isLoadingHistory,
    errorMessage,
    cancelled,
    interrupted,
    incomplete,
    currentStage,
    stageLabel,
    elapsedSeconds,
    hasMessages,
    canRegenerate,
    send,
    regenerate,
    cancel,
    setLearningPath,
    startNewConversation,
    reset,
    loadForNotebook,
    loadConversations,
    selectConversation,
    renameConversation,
    pinConversation,
    archiveConversation,
    removeConversation,
  }
})
