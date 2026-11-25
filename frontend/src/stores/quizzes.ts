import { onScopeDispose, ref } from 'vue'
import { defineStore } from 'pinia'
import {
  createGenerationJob,
  getGenerationJob,
  listQuizzes,
} from '../api/quizzes'
import type {
  GenerationJobStatus,
  JobProgress,
  JobStatus,
  QuizDifficulty,
  QuizItem,
  QuizType,
} from '../api/quizzes'

/** 轮询间隔：生成一题要走 LLM（可能十几秒），2 秒够及时又不至于把后端刷爆 */
const POLL_INTERVAL_MS = 2000

/** 轮询上限：题目生成要多次调 LLM，5 分钟还没结束就认为卡住了，让用户手动重试 */
const JOB_TIMEOUT_MS = 5 * 60 * 1000

/** 单次拉取的题目条数：左栏是摘要列表，不做分页 UI，一屏够用即可 */
const LIST_LIMIT = 50

/** 生成表单的取值范围（后端 count 允许 1..50，界面上只放 1..10，避免一次跑太久） */
export const GENERATION_MIN_COUNT = 1
export const GENERATION_MAX_COUNT = 10

export interface GenerationOptions {
  count: number
  difficulty: QuizDifficulty
  quizType: QuizType
}

export interface GenerationState {
  jobId: string
  status: JobStatus
  progress: JobProgress
}

function messageOf(error: unknown, fallback: string): string {
  return error instanceof Error && error.message ? error.message : fallback
}

/**
 * 题目集 Store：左栏「产物」区的数据源。
 *
 * 两块状态各自独立：
 * - 题目列表：跟着当前笔记本走（`load`）
 * - 生成任务：一次只跟一个 job（`startGeneration` 起轮询，`reset` 停）
 *
 * 轮询放在 store 而不是组件里，是因为「切笔记本要停」这件事必须有人保证：
 * 组件卸载时停、切本时停，只要有一个入口漏掉，旧 job 的结果就会写进新笔记本的列表。
 */
export const useQuizzesStore = defineStore('quizzes', () => {
  /** 当前笔记本的题目 */
  const quizzes = ref<QuizItem[]>([])
  /** 列表加载中 */
  const isLoading = ref(false)
  /** 列表加载失败的可读文案；null 表示没失败 */
  const listError = ref<string | null>(null)
  /** 这份列表属于哪本：用来丢弃「切本之后才回来」的旧响应 */
  const loadedNotebookId = ref<string | null>(null)

  /** 当前生成任务；null 表示界面没有在进行中的任务 */
  const generation = ref<GenerationState | null>(null)
  /** 建任务的请求在飞（防止连点「生成」建出两个 job） */
  const isStarting = ref(false)
  /** 任务级失败文案（建任务失败 / 轮询失败 / 超时） */
  const generationError = ref<string | null>(null)

  let pollTimer: ReturnType<typeof setInterval> | null = null
  /** 上一轮请求还没回来就不再发下一轮：慢后端下避免请求叠在一起 */
  let pollInFlight = false
  /** 轮询起点：超时判断用 */
  let pollStartedAt = 0
  /**
   * 列表请求代次：每次 load / reset 都 +1。
   * 切本时两本的请求可能交叉返回，只有「最后一次发起的那个」才允许写状态，
   * 否则新本的列表会被上一本的慢响应覆盖。
   */
  let listRequestId = 0

  function stopPolling(): void {
    if (pollTimer !== null) {
      clearInterval(pollTimer)
      pollTimer = null
    }
  }

  /** 拉当前笔记本的题目 */
  async function load(notebookId: string): Promise<void> {
    const attempt = ++listRequestId
    isLoading.value = true
    listError.value = null
    try {
      const response = await listQuizzes({ notebookId, limit: LIST_LIMIT, offset: 0 })
      if (attempt !== listRequestId) {
        return
      }
      loadedNotebookId.value = notebookId
      quizzes.value = response.quizzes
    } catch (error) {
      if (attempt === listRequestId) {
        listError.value = messageOf(error, '题目列表加载失败')
      }
    } finally {
      if (attempt === listRequestId) {
        isLoading.value = false
      }
    }
  }

  /**
   * 轮询一次。返回时任务可能已经结束（completed / failed / 超时）。
   */
  async function pollOnce(notebookId: string): Promise<void> {
    const jobId = generation.value?.jobId
    if (!jobId || pollInFlight) {
      return
    }
    if (Date.now() - pollStartedAt > JOB_TIMEOUT_MS) {
      stopPolling()
      generationError.value = '生成超时（超过 5 分钟），任务可能仍在后台跑，稍后刷新题目列表查看'
      return
    }

    pollInFlight = true
    try {
      const job: GenerationJobStatus = await getGenerationJob(notebookId, jobId)
      // 期间又开了新 job：这份结果属于旧任务，丢掉
      if (generation.value?.jobId !== jobId) {
        return
      }
      generation.value = { jobId, status: job.status, progress: job.progress }
      if (job.status === 'completed' || job.status === 'failed') {
        stopPolling()
        if (job.status === 'failed') {
          generationError.value = `生成失败（成功 ${job.progress.completed} / 共 ${job.progress.total} 道）`
        }
        // 成功的题已经落库了，列表得跟着刷新；失败的也可能是部分成功
        await load(notebookId)
      }
    } catch (error) {
      if (generation.value?.jobId === jobId) {
        stopPolling()
        generationError.value = messageOf(error, '查询生成进度失败')
      }
    } finally {
      pollInFlight = false
    }
  }

  function startPolling(notebookId: string): void {
    // 同一时刻只允许一个轮询循环：重复 start 会叠出两个定时器，请求翻倍
    stopPolling()
    pollStartedAt = Date.now()
    pollTimer = setInterval(() => {
      void pollOnce(notebookId)
    }, POLL_INTERVAL_MS)
  }

  /** 建生成任务并立刻开始轮询 */
  async function startGeneration(
    notebookId: string,
    options: GenerationOptions,
  ): Promise<void> {
    if (isStarting.value) {
      return
    }
    const count = Math.min(
      GENERATION_MAX_COUNT,
      Math.max(GENERATION_MIN_COUNT, Math.round(options.count)),
    )
    isStarting.value = true
    generationError.value = null
    generation.value = null
    try {
      const created = await createGenerationJob(notebookId, {
        count,
        difficulty: options.difficulty,
        quiz_type: options.quizType,
      })
      generation.value = {
        jobId: created.job_id,
        status: created.status,
        // 建任务时还没有进度：先用「总共 count 道、0 完成」占位，进度条不至于从 0/0 开始
        progress: { total: count, completed: 0, failed: 0 },
      }
      startPolling(notebookId)
    } catch (error) {
      generationError.value = messageOf(error, '创建生成任务失败')
    } finally {
      isStarting.value = false
    }
  }

  /** 关掉进度面板：停轮询、清任务状态（不动题目列表） */
  function dismissGeneration(): void {
    stopPolling()
    generation.value = null
    generationError.value = null
  }

  /** 切笔记本 / 登出：停轮询并把两份状态都清掉，新本不能看到上一本的东西 */
  function reset(): void {
    stopPolling()
    // 让在飞的列表响应作废，别把上一本的结果写回来
    listRequestId += 1
    pollInFlight = false
    generation.value = null
    generationError.value = null
    quizzes.value = []
    loadedNotebookId.value = null
    listError.value = null
    isLoading.value = false
  }

  // 组件作用域销毁（离开工作台）时别留下定时器
  onScopeDispose(stopPolling)

  return {
    quizzes,
    isLoading,
    listError,
    loadedNotebookId,
    generation,
    isStarting,
    generationError,
    load,
    startGeneration,
    dismissGeneration,
    reset,
    stopPolling,
  }
})
