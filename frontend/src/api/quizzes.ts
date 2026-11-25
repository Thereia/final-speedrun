import http from './index'

/**
 * 题目集 API 客户端。
 *
 * 契约来源：`backend/api/quizzes.py`（后端 5 个端点，前端用到 4 个；
 * `GET /user/quiz-history` 属于全局做题历史页，那条链路在 `pages/UserQuizHistory.vue` 里，
 * 不搬到这里，免得两处各写一份）。
 *
 * 鉴权不用手写：`api/index.ts` 的请求拦截器从 localStorage 取 access_token 补 Authorization。
 */

/** 难度：后端只认这三个值，`null` 表示题目没标注难度 */
export type QuizDifficulty = 'easy' | 'medium' | 'hard'

/** 题目来源：课件题（走向量检索产生的题）或试卷题 */
export type QuizType = 'material_quiz' | 'past_exam_quiz'

/** 生成任务的状态机：pending → in_progress → completed / failed */
export type JobStatus = 'pending' | 'in_progress' | 'completed' | 'failed'

/** 题目列表里的单条题目（GET /quizzes 的 quizzes 元素，也是生成任务返回的 quizzes 元素） */
export interface QuizItem {
  id: string
  question: string
  difficulty: QuizDifficulty | null
  quiz_type: QuizType
  /** 选择题是选项文本数组；填空题是 null（靠这两种形状区分做题控件） */
  options: string[] | null
}

export interface Pagination {
  total: number
  limit: number
  offset: number
}

export interface QuizzesResponse {
  quizzes: QuizItem[]
  pagination: Pagination
}

/** POST generate-job 的请求体：count 由后端校验 1..50 */
export interface GenerateJobRequest {
  count: number
  difficulty: QuizDifficulty
  quiz_type: QuizType
  topic?: string
}

/** POST generate-job 的响应：拿到 job_id 后前端开始轮询 */
export interface GenerationJobCreated {
  job_id: string
  status: JobStatus
  created_at: string
}

export interface JobProgress {
  total: number
  completed: number
  failed: number
}

/** GET generate-job/{job_id} 的响应 */
export interface GenerationJobStatus {
  job_id: string
  status: JobStatus
  progress: JobProgress
  /** 已落库的题目：进度条之外还能预览生成了什么 */
  quizzes: QuizItem[]
  created_at: string
  completed_at: string | null
}

export interface SubmitAnswerRequest {
  user_answer: string
  time_spent_seconds: number
}

/** 前端侧的提交参数：后端字段名留在这里，调用方只说「哪题、什么类型、写了什么、花了多久」 */
export interface SubmitAnswerArgs {
  quizType: QuizType
  answer: string
  timeSpentSeconds: number
}

/** POST submit 的响应：注意 quiz 里的类型字段叫 `type`，不叫 `quiz_type` */
export interface SubmitAnswerResult {
  is_correct: boolean
  correct_answer: string
  user_answer: string
  /** 这道题的第几次作答（同一题重复做会累加） */
  attempt_number: number
  quiz: {
    id: string
    type: QuizType
    question: string
    difficulty: QuizDifficulty | null
    options: string[] | null
  }
}

export interface ListQuizzesParams {
  notebookId: string
  difficulty?: QuizDifficulty
  limit?: number
  offset?: number
}

/**
 * `options` 在库里是 JSONB：正常回数组，历史脏数据可能是字符串或 null。
 * 这里统一收敛成「数组或 null」，做题控件只面对两种形状。
 */
function normalizeQuiz(item: QuizItem): QuizItem {
  return {
    id: item.id,
    question: item.question,
    difficulty: item.difficulty ?? null,
    quiz_type: item.quiz_type,
    options: Array.isArray(item.options) && item.options.length > 0 ? item.options : null,
  }
}

/** GET /quizzes?notebook_id=… —— 当前笔记本的题目（后端按难度、id 排序） */
export async function listQuizzes(params: ListQuizzesParams): Promise<QuizzesResponse> {
  const { data } = await http.get<QuizzesResponse>('/quizzes', {
    params: {
      notebook_id: params.notebookId,
      difficulty: params.difficulty,
      limit: params.limit,
      offset: params.offset,
    },
  })
  return {
    quizzes: (data.quizzes ?? []).map(normalizeQuiz),
    pagination: data.pagination ?? { total: 0, limit: 0, offset: 0 },
  }
}

/** POST /notebooks/{id}/quizzes/generate-job —— 建异步生成任务，立刻返回 job_id */
export async function createGenerationJob(
  notebookId: string,
  body: GenerateJobRequest,
): Promise<GenerationJobCreated> {
  const { data } = await http.post<GenerationJobCreated>(
    `/notebooks/${encodeURIComponent(notebookId)}/quizzes/generate-job`,
    body,
  )
  return data
}

/** GET /notebooks/{id}/quizzes/generate-job/{job_id} —— 轮询用 */
export async function getGenerationJob(
  notebookId: string,
  jobId: string,
): Promise<GenerationJobStatus> {
  const { data } = await http.get<GenerationJobStatus>(
    `/notebooks/${encodeURIComponent(notebookId)}/quizzes/generate-job/${encodeURIComponent(jobId)}`,
  )
  return {
    ...data,
    progress: data.progress ?? { total: 0, completed: 0, failed: 0 },
    quizzes: (data.quizzes ?? []).map(normalizeQuiz),
  }
}

/**
 * POST /notebooks/{id}/quizzes/{quiz_id}/submit?quiz_type=…
 *
 * quiz_type 必须显式传：后端默认 material_quiz，不传的话试卷题永远提交不上。
 */
export async function submitQuizAnswer(
  notebookId: string,
  quizId: string,
  args: SubmitAnswerArgs,
): Promise<SubmitAnswerResult> {
  const body: SubmitAnswerRequest = {
    user_answer: args.answer,
    time_spent_seconds: args.timeSpentSeconds,
  }
  const { data } = await http.post<SubmitAnswerResult>(
    `/notebooks/${encodeURIComponent(notebookId)}/quizzes/${encodeURIComponent(quizId)}/submit`,
    body,
    { params: { quiz_type: args.quizType } },
  )
  return data
}
