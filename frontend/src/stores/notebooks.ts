import { computed, onScopeDispose, ref } from 'vue'
import { defineStore } from 'pinia'
import {
  createNotebook as createNotebookApi,
  deleteNotebook as deleteNotebookApi,
  getNotebook,
  listNotebooks,
  updateNotebook as updateNotebookApi,
} from '../api/notebooks'
import type { NotebookDetail, NotebookFile, NotebookSummary, NotebookUpdate } from '../api/notebooks'
import { loadNotebookMessages, streamNotebookChat } from '../api/chat'
import type {
  ChatHistoryMessage,
  ChatOptions,
  ChatRequest,
  ChatSource,
  LearningPath,
  Message,
  MessageRole,
} from '../types'

/** 前端消息自增序号：与时间戳组合成稳定且唯一的列表 key */
let messageSeq = 0

/** 刷新页面后回到上次打开的笔记本；工作区只留这一个本地键 */
export const ACTIVE_NOTEBOOK_KEY = 'notebook_active_id'

/** 笔记本已不存在（被删 / 不是我的）时的统一提示 */
const NOTEBOOK_GONE = '笔记本已不存在'

/** 工具名 → 给人看的中文 */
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

function readActiveNotebookId(): string | null {
  if (typeof localStorage === 'undefined') {
    return null
  }
  return localStorage.getItem(ACTIVE_NOTEBOOK_KEY)
}

function persistActiveNotebook(notebookId: string | null): void {
  if (typeof localStorage === 'undefined') {
    return
  }
  if (notebookId) {
    localStorage.setItem(ACTIVE_NOTEBOOK_KEY, notebookId)
  } else {
    localStorage.removeItem(ACTIVE_NOTEBOOK_KEY)
  }
}

/** 接口错误里的 HTTP 状态码（axios 拦截器已把失败收敛成 ApiRequestError） */
function statusOf(error: unknown): number | undefined {
  if (typeof error !== 'object' || error === null) {
    return undefined
  }
  return (error as { status?: number }).status
}

function messageOf(error: unknown, fallback: string): string {
  return error instanceof Error && error.message ? error.message : fallback
}

function createMessage(
  role: MessageRole,
  content: string,
  extra?: Partial<
    Pick<Message, 'knowledge_points' | 'selected_tools' | 'streaming' | 'fileIds'>
  >,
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
 * 本地列表按后端的排序口径排：置顶优先，其次最近消息倒序（NULL 用 updated_at 兜底）。
 * 置顶 / 取消置顶 / 重命名之后就靠它把顺序立刻摆正，不必等下一次刷新。
 */
function sortNotebooks(list: NotebookSummary[]): NotebookSummary[] {
  const timeValue = (iso: string | null | undefined): number => {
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
    const lastA = timeValue(a.last_message_at ?? a.updated_at)
    const lastB = timeValue(b.last_message_at ?? b.updated_at)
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

/**
 * 笔记本 Store：列表 + 当前打开的笔记本 + 本笔记本的消息与流式状态。
 *
 * 一本笔记本就是一段对话，所以只有一个 id：`currentNotebookId`。
 * 打开一本就是打开一段对话：
 * - `openNotebook(id)` 一次完成「切当前 + 拉详情 + 拉消息」
 * - 一轮问答走 POST /notebooks/{id}/chat/stream（请求体没有 conversation_id）
 * - done 帧回 `notebook_id`，用来回填当前笔记本并刷新列表计数
 *
 * 刷新恢复：store 初始的 `currentNotebookId` 取自 localStorage 的
 * `notebook_active_id`（AppShell 进入工作区时据此打开）。
 */
export const useNotebooksStore = defineStore('notebooks', () => {
  /** 当前用户的笔记本卡片数据（左栏的笔记本列表） */
  const notebooks = ref<NotebookSummary[]>([])
  /** 列表加载中 */
  const isLoadingList = ref(false)
  /** 单个笔记本详情加载中 */
  const isLoadingDetail = ref(false)
  /** 新建/改名/置顶/归档/删除等写操作进行中 */
  const isSaving = ref(false)
  /** 最近一次失败的可读文案 */
  const errorMessage = ref<string | null>(null)
  /** 当前打开的笔记本详情（含文件列表） */
  const currentNotebook = ref<NotebookDetail | null>(null)
  /** 当前打开的笔记本；工作区唯一的 id */
  const currentNotebookId = ref<string | null>(readActiveNotebookId())

  /** 当前笔记本的消息 */
  const messages = ref<Message[]>([])
  const learningPath = ref<LearningPath>('C')
  /** 正在流式回答（与列表/详情的 loading 是两件事） */
  const isLoading = ref(false)
  /** 历史消息加载中 */
  const isLoadingHistory = ref(false)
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

  const hasNotebooks = computed<boolean>(() => notebooks.value.length > 0)
  const notebookCount = computed<number>(() => notebooks.value.length)
  const files = computed(() => currentNotebook.value?.files ?? [])
  const hasMessages = computed<boolean>(() => messages.value.length > 0)
  const stageLabel = computed<string | null>(() => currentStage.value?.label ?? null)

  /**
   * 问答的检索范围：只记**没勾的**那几份，空集合就是全选。
   *
   * 与出题弹层同一个取法（`QuizGenerateDialog.vue` 的 `deselectedIds`）：默认全选
   * 于是不需要初始化动作，晚到的文件也自动算上；反过来存「已选」，每次拉完详情都
   * 得把当时的文件重抄一遍，容易抄漏。
   */
  const deselectedFileIds = ref<string[]>([])
  /** 能进向量检索的资料只有课件（试卷不切块），选择器只列它们 */
  const scopeCandidates = computed<NotebookFile[]>(() =>
    files.value.filter((file) => file.category !== 'exam'),
  )
  /** 已勾选的课件 id（按笔记本里的原始顺序，勾选顺序不影响请求体） */
  const scopedFileIds = computed<string[]>(() =>
    scopeCandidates.value
      .filter((file) => !deselectedFileIds.value.includes(file.file_id))
      .map((file) => file.file_id),
  )

  function toggleScopedFile(fileId: string, selected: boolean): void {
    const rest = deselectedFileIds.value.filter((id) => id !== fileId)
    deselectedFileIds.value = selected ? rest : [...rest, fileId]
  }

  function selectAllScopedFiles(): void {
    deselectedFileIds.value = []
  }

  function selectNoScopedFiles(): void {
    deselectedFileIds.value = scopeCandidates.value.map((file) => file.file_id)
  }

  /**
   * 要提交的 `file_ids`：全选与一份都不勾都返回 undefined（= 不限定）。
   *
   * 后端契约把「省略 / 空数组」定为「全部已启用资料」，所以同义就只留一种写法：
   * 全选不传（走默认路径），一份都不勾按契约也是全部，同样不传——绝不发一个会被
   * 读成「什么都不查」的空数组。部分选择才传，那才是真正的收窄。
   */
  function requestFileIds(): string[] | undefined {
    const selected = scopedFileIds.value
    if (selected.length === 0 || selected.length === scopeCandidates.value.length) {
      return undefined
    }
    return selected
  }

  let controller: AbortController | null = null
  let timer: ReturnType<typeof setInterval> | null = null
  /**
   * 流式代次：切换笔记本 / 清空工作区都会 +1。
   * 在途请求的回调发现代次变了就丢弃，避免把上一本的回答写进新的一本。
   */
  let generation = 0

  function stopTimer(): void {
    if (timer !== null) {
      clearInterval(timer)
      timer = null
    }
  }

  /** 清掉一轮请求的临时状态（取消 / 中断 / 阶段 / 计时） */
  function resetStreamFlags(): void {
    cancelled.value = false
    interrupted.value = false
    incomplete.value = false
    currentStage.value = null
    elapsedSeconds.value = 0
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
      // 这条提问当时的检索范围：库里 NULL / 空数组都是「全部」→ undefined，
      // 与 `requestFileIds()` 的语义（undefined = 不限定）只留一种写法
      fileIds: item.file_ids?.length ? item.file_ids : undefined,
      timestamp: item.created_at,
    }))
  }

  /** 把列表里的某一项换成后端返回的最新值，并按后端口径重排 */
  function replaceNotebook(updated: NotebookSummary): void {
    notebooks.value = sortNotebooks(
      notebooks.value.map((notebook) =>
        notebook.notebook_id === updated.notebook_id ? updated : notebook,
      ),
    )
    if (currentNotebook.value?.notebook_id === updated.notebook_id) {
      currentNotebook.value = {
        ...currentNotebook.value,
        title: updated.title,
        updated_at: updated.updated_at,
        last_message_at: updated.last_message_at,
        message_count: updated.message_count,
        is_pinned: updated.is_pinned,
        is_archived: updated.is_archived,
      }
    }
  }

  /** 从本地列表移除；删的是当前这本就一并清空工作区 */
  function removeNotebookLocally(notebookId: string, message: string | null): void {
    notebooks.value = notebooks.value.filter(
      (notebook) => notebook.notebook_id !== notebookId,
    )
    if (currentNotebookId.value === notebookId) {
      clearCurrent()
    }
    if (message) {
      errorMessage.value = message
    }
  }

  /** 拉取笔记本列表（左栏）；失败给出可读文案，不抛异常 */
  async function fetchNotebooks(): Promise<void> {
    isLoadingList.value = true
    errorMessage.value = null
    try {
      notebooks.value = sortNotebooks((await listNotebooks()) ?? [])
      // 当前详情的计数跟着列表刷新，避免「刚聊完消息数还是旧值」
      const current = notebooks.value.find(
        (notebook) => notebook.notebook_id === currentNotebookId.value,
      )
      if (current && currentNotebook.value) {
        currentNotebook.value = {
          ...currentNotebook.value,
          title: current.title,
          updated_at: current.updated_at,
          last_message_at: current.last_message_at,
          message_count: current.message_count,
          is_pinned: current.is_pinned,
          is_archived: current.is_archived,
        }
      }
    } catch (error) {
      errorMessage.value = messageOf(error, '笔记本列表加载失败')
    } finally {
      isLoadingList.value = false
    }
  }

  /**
   * 新建笔记本；成功后插到列表最前面。
   * 「新建笔记本」就是建一个空本：调用方拿到 id 直接 openNotebook 进入。
   */
  async function createNotebook(title: string): Promise<NotebookSummary | null> {
    const trimmed = title.trim()
    if (trimmed.length === 0 || isSaving.value) {
      return null
    }
    isSaving.value = true
    errorMessage.value = null
    try {
      const created = await createNotebookApi(trimmed)
      notebooks.value = sortNotebooks([created, ...notebooks.value])
      return created
    } catch (error) {
      errorMessage.value = messageOf(error, '新建笔记本失败')
      return null
    } finally {
      isSaving.value = false
    }
  }

  /** 拉取单个笔记本详情（含文件列表）；文件上传 / 删除后也走它刷新 */
  async function fetchNotebook(notebookId: string): Promise<void> {
    currentNotebookId.value = notebookId
    currentNotebook.value = null
    isLoadingDetail.value = true
    errorMessage.value = null
    try {
      const detail = await getNotebook(notebookId)
      if (currentNotebookId.value === notebookId) {
        currentNotebook.value = detail
      }
    } catch (error) {
      if (currentNotebookId.value === notebookId) {
        errorMessage.value = messageOf(error, '笔记本加载失败')
      }
    } finally {
      if (currentNotebookId.value === notebookId) {
        isLoadingDetail.value = false
      }
    }
  }

  /** 拉本笔记本的历史消息；切本前先清空，旧消息不会残留在新的一本里 */
  async function loadMessages(notebookId: string): Promise<void> {
    isLoadingHistory.value = true
    messages.value = []
    try {
      const history = await loadNotebookMessages(notebookId)
      if (currentNotebookId.value === notebookId) {
        messages.value = toMessages(history)
      }
    } catch (error) {
      if (currentNotebookId.value === notebookId) {
        errorMessage.value = messageOf(error, '历史消息加载失败')
      }
    } finally {
      if (currentNotebookId.value === notebookId) {
        isLoadingHistory.value = false
      }
    }
  }

  /**
   * 打开一个笔记本：切当前 + 拉详情 + 拉消息，一次完成。
   *
   * 切到另一本时先同步清空消息、作废在途请求并置 loading，
   * 用户不会看到上一本的旧消息挂在新标题下面。
   */
  async function openNotebook(notebookId: string): Promise<void> {
    // 流式回答进行中又点回当前这一行：不要清空正在写的气泡，等这一轮跑完
    if (currentNotebookId.value === notebookId && isLoading.value) {
      return
    }
    if (currentNotebookId.value !== notebookId) {
      generation += 1
      controller?.abort()
      controller = null
      stopTimer()
      resetStreamFlags()
      isLoading.value = false
      messages.value = []
      errorMessage.value = null
      // 勾选是这本笔记本的事：换一本就回到全选，别把上一本的 id 带过去
      deselectedFileIds.value = []
    }
    currentNotebookId.value = notebookId
    persistActiveNotebook(notebookId)
    await Promise.all([fetchNotebook(notebookId), loadMessages(notebookId)])
  }

  /**
   * PATCH 的公共路径：改名 / 置顶 / 归档。
   *
   * 失败文案用后端 envelope 的 message（例如「笔记本标题不能为空」）；
   * 404 说明笔记本已被删（或不是我的），按「已不存在」处理并从列表移除。
   */
  async function patchNotebook(
    notebookId: string,
    patch: NotebookUpdate,
    fallback: string,
  ): Promise<boolean> {
    if (isSaving.value) {
      return false
    }
    isSaving.value = true
    errorMessage.value = null
    try {
      const updated = await updateNotebookApi(notebookId, patch)
      replaceNotebook(updated)
      return true
    } catch (error) {
      if (statusOf(error) === 404) {
        removeNotebookLocally(notebookId, NOTEBOOK_GONE)
        return false
      }
      errorMessage.value = messageOf(error, fallback)
      return false
    } finally {
      isSaving.value = false
    }
  }

  /** 重命名笔记本：成功后只更新这一项，不重新拉整个列表 */
  async function renameNotebook(notebookId: string, title: string): Promise<boolean> {
    const trimmed = title.trim()
    if (trimmed.length === 0) {
      return false
    }
    return patchNotebook(notebookId, { title: trimmed }, '重命名笔记本失败')
  }

  /** 置顶 / 取消置顶：按后端排序口径重排本地列表，顺序立刻正确 */
  async function setPinned(notebookId: string, isPinned: boolean): Promise<boolean> {
    return patchNotebook(
      notebookId,
      { is_pinned: isPinned },
      isPinned ? '置顶笔记本失败' : '取消置顶失败',
    )
  }

  /**
   * 归档 / 取消归档：只换列表里的这一项，不切当前笔记本。
   * 归档不会清掉置顶或标题，分组与顺序都由列表组件按最新值渲染。
   */
  async function setArchived(notebookId: string, isArchived: boolean): Promise<boolean> {
    return patchNotebook(
      notebookId,
      { is_archived: isArchived },
      isArchived ? '归档笔记本失败' : '取消归档失败',
    )
  }

  /** 删除笔记本：成功即从列表移除；第二次删（404）同样移除并提示「已不存在」 */
  async function deleteNotebook(notebookId: string): Promise<boolean> {
    if (isSaving.value) {
      return false
    }
    isSaving.value = true
    errorMessage.value = null
    try {
      await deleteNotebookApi(notebookId)
      removeNotebookLocally(notebookId, null)
      return true
    } catch (error) {
      if (statusOf(error) === 404) {
        removeNotebookLocally(notebookId, NOTEBOOK_GONE)
        return false
      }
      errorMessage.value = messageOf(error, '删除笔记本失败')
      return false
    } finally {
      isSaving.value = false
    }
  }

  /** 清空当前工作区状态（登出 / 当前本被删） */
  function clearCurrent(): void {
    generation += 1
    controller?.abort()
    controller = null
    stopTimer()
    isLoading.value = false
    currentNotebookId.value = null
    currentNotebook.value = null
    messages.value = []
    deselectedFileIds.value = []
    persistActiveNotebook(null)
    resetStreamFlags()
    errorMessage.value = null
  }

  /** 放弃当前请求。用户主动操作，不算错误。 */
  function cancel(): void {
    if (!controller) return
    cancelled.value = true
    controller.abort()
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
    /**
     * 这一轮提交的检索范围（undefined = 全部）。普通发送取选择器当前状态，
     * 重新生成取**上一条提问当时**记下的那份。
     */
    fileIds?: string[]
    /** 取消 / 失败时还原这条消息（重新生成用）；不传则按「发送」处理 */
    restore?: () => void
  }): Promise<void> {
    const notebook = currentNotebookId.value
    if (notebook === null) {
      errorMessage.value = '请先打开一个笔记本'
      return
    }

    const attempt = generation
    isLoading.value = true
    errorMessage.value = null
    resetStreamFlags()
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

    function appendStage(targetId: string, text: string): void {
      const target = messages.value.find((m) => m.id === targetId)
      const done = target?.stages ?? []
      if (!done.includes(text)) {
        patchMessage(targetId, { stages: [...done, text] })
      }
    }

    try {
      const request: ChatRequest & ChatOptions = {
        message: run.question,
        learning_path: learningPath.value,
        // 只有重新生成才带这个字段，普通发送的请求体保持原样
        ...(run.regenerate ? { regenerate: true } : {}),
        // 空数组与省略同义，所以没有范围时干脆不写这个键
        ...(run.fileIds && run.fileIds.length > 0 ? { file_ids: run.fileIds } : {}),
        signal: controller.signal,
      }

      await streamNotebookChat(notebook, request, {
        onStage: (stage, label, detail) => {
          if (!isCurrent()) return
          currentStage.value = { id: stage, label }
          // 累积到该条消息，回答结束后仍能看到走过哪些阶段；
          // 有真实数据（检索到几段、选了几个工具）就一起记，与后端落库格式保持一致
          const text = detail ? `${label} · ${detail}` : label
          appendStage(assistantId, text)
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
          // done 帧是「这一轮属于哪本」的权威来源：回填单 id 并记住
          if (payload.notebook_id) {
            currentNotebookId.value = payload.notebook_id
            persistActiveNotebook(payload.notebook_id)
          }
          patchMessage(assistantId, {
            knowledge_points: payload.knowledge_points,
            selected_tools: payload.selected_tools,
            invalidCitations: payload.invalid_citations ?? [],
          })
          // 聊完刷新列表：标题/条数/最近时间才能出现，顺序也可能跟着变
          void fetchNotebooks()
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
   * 笔记本本身就是这段对话，请求体不再带 conversation_id；
   * 后端按 current user + notebook 续上下文。
   */
  async function send(content: string): Promise<void> {
    const text = content.trim()
    if (currentNotebookId.value === null) {
      errorMessage.value = '请先打开一个笔记本'
      return
    }
    if (text.length === 0 || isLoading.value) {
      return
    }

    // 范围在这一刻定格并记在提问上：重新生成要沿用它，不能事后按选择器重算
    const fileIds = requestFileIds()
    const assistantMessage = createMessage('assistant', '', { streaming: true })
    messages.value = [
      ...messages.value,
      createMessage('user', text, { fileIds }),
      assistantMessage,
    ]

    await runStream({ assistantId: assistantMessage.id, question: text, fileIds })
  }

  /**
   * 重新生成末尾那条回答。
   *
   * 不新增用户气泡：提问取最后一条用户消息，后端忽略请求里的 message、
   * 从库里重跑并原地替换末尾回答。取消 / 失败时把旧回答（正文、知识点、
   * 工具、来源、阶段）完整还原成调用前的样子。
   *
   * 检索范围沿用**那条提问当时**的范围（记在消息上），不读选择器的当前状态：
   * 用户改完勾选再点「重新生成」，问的还是同一句话，凭什么换一批资料。
   */
  async function regenerate(): Promise<void> {
    if (!currentNotebookId.value || isLoading.value) {
      return
    }
    const last = messages.value[messages.value.length - 1]
    if (!last || last.role !== 'assistant') {
      return
    }
    const lastUser = messages.value.slice().reverse().find((message) => message.role === 'user')
    const question = lastUser?.content.trim()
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
      fileIds: lastUser?.fileIds,
      restore,
    })
  }

  /** 末尾那条助手消息能否重新生成：有打开的笔记本、不在流式中、末尾是助手消息 */
  const canRegenerate = computed<boolean>(() => {
    if (isLoading.value || !currentNotebookId.value) {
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
    notebooks,
    isLoadingList,
    isLoadingDetail,
    isSaving,
    errorMessage,
    currentNotebook,
    currentNotebookId,
    messages,
    learningPath,
    isLoading,
    isLoadingHistory,
    cancelled,
    interrupted,
    incomplete,
    currentStage,
    stageLabel,
    elapsedSeconds,
    hasNotebooks,
    notebookCount,
    files,
    hasMessages,
    canRegenerate,
    // 检索范围选择器（「只在这些资料里检索」）
    scopeCandidates,
    scopedFileIds,
    toggleScopedFile,
    selectAllScopedFiles,
    selectNoScopedFiles,
    requestFileIds,
    fetchNotebooks,
    createNotebook,
    fetchNotebook,
    loadMessages,
    openNotebook,
    renameNotebook,
    setPinned,
    setArchived,
    deleteNotebook,
    clearCurrent,
    send,
    regenerate,
    cancel,
    setLearningPath,
    runStream,
  }
})
