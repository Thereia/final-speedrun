import { onScopeDispose, ref } from 'vue'
import { defineStore } from 'pinia'
import {
  createQuizSet,
  deleteQuizSet,
  duplicateQuizSet,
  fillQuizSetFailures,
  listQuizSets,
  renameQuizSet,
} from '../api/quiz-sets'
import type { CreateQuizSetOptions, QuizSet, QuizSetStatus } from '../api/quiz-sets'

/**
 * 试题集 Store：产物区的唯一数据源。
 *
 * 数据流只有一条：`GET /quiz-sets?notebook_id=` → `sets`。
 * 「生成中」不再是前端单独维护的一块进度状态（那正是旧实现刷新就丢的原因），
 * 而是列表里一张 status=pending/running 的灰卡；有灰卡就 2 秒轮询，全终结就停。
 */

/** 轮询间隔：装不下 SSE（§4 明确不做推送），2 秒和旧实现一致 */
export const QUIZ_SET_POLL_INTERVAL_MS = 2000

/** 生成表单的数量区间：后端允许 1..50，界面上限收到 10，避免一次跑太久 */
export const QUIZ_SET_MIN_COUNT = 1
export const QUIZ_SET_MAX_COUNT = 10

/** 还在生成中的两个状态：只有它们需要轮询 */
const LIVE_STATUSES: readonly QuizSetStatus[] = ['pending', 'running']

function messageOf(error: unknown, fallback: string): string {
  return error instanceof Error && error.message ? error.message : fallback
}

function isLive(set: QuizSet): boolean {
  return LIVE_STATUSES.includes(set.status)
}

export const useQuizSetsStore = defineStore('quizSets', () => {
  /** 当前笔记本的套卡（后端已按创建时间倒序） */
  const sets = ref<QuizSet[]>([])
  /** 首屏加载中（后续轮询不再翻成 true，卡片不闪） */
  const isLoading = ref(false)
  /** 列表加载失败的可读文案 */
  const listError = ref<string | null>(null)
  /** 列表属于哪本：丢弃「切本之后才回来」的旧响应 */
  const loadedNotebookId = ref<string | null>(null)

  /** 建套卡的请求在飞（防连点生成两个） */
  const isStarting = ref(false)
  /** 卡片动作失败时的文案（改名 / 重练 / 补全 / 删除 / 生成） */
  const actionError = ref<string | null>(null)
  /** 正在执行动作的套卡 id：按钮禁用，同一条卡不会并发发两个请求 */
  const busySetId = ref<string | null>(null)

  let pollTimer: ReturnType<typeof setInterval> | null = null
  /** 上一轮请求还没回来就不再发下一轮，慢后端下避免请求叠加 */
  let pollInFlight = false
  /** 请求代次：切本 / reset 后旧响应作废 */
  let listRequestId = 0

  function stopPolling(): void {
    if (pollTimer !== null) {
      clearInterval(pollTimer)
      pollTimer = null
    }
  }

  /** 有灰卡才轮询；全终结立刻停 —— 停止条件只写这一处 */
  function syncPolling(notebookId: string): void {
    const needsPolling = sets.value.some(isLive)
    if (!needsPolling) {
      stopPolling()
      return
    }
    if (pollTimer !== null) {
      return
    }
    pollTimer = setInterval(() => {
      void poll(notebookId)
    }, QUIZ_SET_POLL_INTERVAL_MS)
  }

  function applyList(notebookId: string, list: QuizSet[]): void {
    loadedNotebookId.value = notebookId
    sets.value = list
    syncPolling(notebookId)
  }

  /** 拉一次列表；首屏以外的刷新不动 isLoading（卡片原地更新，不闪骨架） */
  async function load(notebookId: string, options: { silent?: boolean } = {}): Promise<void> {
    const attempt = ++listRequestId
    if (!options.silent) {
      isLoading.value = true
    }
    listError.value = null
    try {
      const list = await listQuizSets(notebookId)
      if (attempt !== listRequestId) {
        return
      }
      applyList(notebookId, list)
    } catch (error) {
      if (attempt === listRequestId) {
        listError.value = messageOf(error, '试题集加载失败')
        // 拉失败就别继续轮询：错误文案已经说明问题，继续刷只会更吵
        stopPolling()
      }
    } finally {
      if (attempt === listRequestId) {
        isLoading.value = false
      }
    }
  }

  /** 轮询入口：一次只放一个请求在飞 */
  async function poll(notebookId: string): Promise<void> {
    if (pollInFlight) {
      return
    }
    pollInFlight = true
    try {
      await load(notebookId, { silent: true })
    } finally {
      pollInFlight = false
    }
  }

  /** 用后端返回的最新实体替换列表里的同一张卡；不在列表里就插到最前 */
  function replaceSet(updated: QuizSet): void {
    const index = sets.value.findIndex((item) => item.id === updated.id)
    if (index === -1) {
      sets.value = [updated, ...sets.value]
      return
    }
    sets.value = sets.value.map((item) => (item.id === updated.id ? updated : item))
  }

  /** 卡片动作的统一收尾：拿到的实体回填 → 按新状态决定要不要开始轮询 */
  function finishAction(updated: QuizSet): void {
    replaceSet(updated)
    if (loadedNotebookId.value) {
      syncPolling(loadedNotebookId.value)
    }
  }

  async function runAction(setId: string, run: () => Promise<void>): Promise<boolean> {
    if (busySetId.value !== null) {
      return false
    }
    busySetId.value = setId
    actionError.value = null
    try {
      await run()
      return true
    } catch (error) {
      actionError.value = messageOf(error, '操作失败，请重试')
      return false
    } finally {
      busySetId.value = null
    }
  }

  /**
   * 生成一套题。
   *
   * POST 返回的实体已经是 pending（§4），直接插到列表最前渲染灰卡，
   * 不等下一次列表刷新 —— 用户点完立刻看到东西，这也是旧实现缺的那一步。
   */
  async function startGeneration(
    notebookId: string,
    options: CreateQuizSetOptions,
  ): Promise<boolean> {
    if (isStarting.value) {
      return false
    }
    const count = Math.min(
      QUIZ_SET_MAX_COUNT,
      Math.max(QUIZ_SET_MIN_COUNT, Math.round(options.count)),
    )
    isStarting.value = true
    actionError.value = null
    try {
      const created = await createQuizSet(notebookId, { ...options, count })
      // 切本之后才回来的响应：插到新本的列表里就是错的
      if (loadedNotebookId.value && loadedNotebookId.value !== notebookId) {
        return true
      }
      loadedNotebookId.value = notebookId
      sets.value = [created, ...sets.value.filter((item) => item.id !== created.id)]
      syncPolling(notebookId)
      return true
    } catch (error) {
      actionError.value = messageOf(error, '创建试题集失败')
      return false
    } finally {
      isStarting.value = false
    }
  }

  /** 改名：PATCH 返回更新后的实体 */
  async function rename(setId: string, title: string): Promise<boolean> {
    const trimmed = title.trim()
    if (trimmed.length === 0) {
      return false
    }
    return runAction(setId, async () => {
      finishAction(await renameQuizSet(setId, trimmed))
    })
  }

  /** 重练：复制成一张新套卡，插到最前，不调 LLM */
  async function duplicate(setId: string): Promise<boolean> {
    return runAction(setId, async () => {
      finishAction(await duplicateQuizSet(setId))
    })
  }

  /** 补全失败 / 重试：同一个动作端点，返回后卡片变回灰卡并恢复轮询 */
  async function fillFailures(setId: string): Promise<boolean> {
    return runAction(setId, async () => {
      finishAction(await fillQuizSetFailures(setId))
    })
  }

  /** 删除：204 没有响应体，本地摘掉这一张；轮询条件跟着重算 */
  async function remove(setId: string): Promise<boolean> {
    return runAction(setId, async () => {
      await deleteQuizSet(setId)
      sets.value = sets.value.filter((item) => item.id !== setId)
      if (loadedNotebookId.value) {
        syncPolling(loadedNotebookId.value)
      }
    })
  }

  function dismissActionError(): void {
    actionError.value = null
  }

  /** 切笔记本 / 登出：停轮询、作废在飞响应、清空列表 */
  function reset(): void {
    stopPolling()
    listRequestId += 1
    pollInFlight = false
    sets.value = []
    loadedNotebookId.value = null
    listError.value = null
    isLoading.value = false
    isStarting.value = false
    actionError.value = null
    busySetId.value = null
  }

  // 离开工作台时别留下定时器：套卡在后端继续生成，回来重新拉列表即可
  onScopeDispose(stopPolling)

  return {
    sets,
    isLoading,
    listError,
    loadedNotebookId,
    isStarting,
    actionError,
    busySetId,
    load,
    startGeneration,
    rename,
    duplicate,
    fillFailures,
    remove,
    dismissActionError,
    reset,
    stopPolling,
  }
})
