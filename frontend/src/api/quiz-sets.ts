import http from './index'
import type { QuizDifficulty, QuizType } from './quizzes'

/**
 * 试题集（quiz set）API 客户端。
 *
 * 契约来源：`docs/quiz-set-design.md` §2（实体）、§4（接口形状）。
 * 后端在另一个分支并行实现，所以这里把「前端读什么」写死在一处：枚举与计数字段
 * 缺失时退回安全值（同一张卡的坏字段不该让整页渲染不出来，见 toQuizSet / toAttempt），
 * 界面只面对一种形状（同 api/notebooks.ts 的 toSummary）。统计是例外——那是后端算
 * 出来的结论，缺了就报错，不自己补算（见 toStats）。
 *
 * 与旧接口的关系：题目不再散在笔记本上，产物区只认 `GET /quiz-sets`；
 * 做题仍走老的 submit（§4 明确 `quiz_type` 参数保留兼容，内部不再分支）。
 */

/** §3 的六个状态，卡片按它分四类渲染（见 lib/quiz-set-cards.ts） */
export type QuizSetStatus =
  | 'pending'
  | 'running'
  | 'completed'
  | 'partial'
  | 'failed'
  | 'interrupted'

/** 出题来源：课件题 / 试卷题（原来两张表的差异收敛到这一列） */
export type QuizSetSource = 'material' | 'past_exam'

/** 生成出来的是 LLM 出的，还是「重练」复制出来的 */
export type QuizSetOrigin = 'generated' | 'cloned'

/** §2.1 试题集实体（列表与详情共用的那部分字段） */
export interface QuizSet {
  id: string
  notebook_id: string
  title: string
  source: QuizSetSource
  difficulty: QuizDifficulty
  requested_count: number
  generated_count: number
  failed_count: number
  status: QuizSetStatus
  origin: QuizSetOrigin
  /** 最后一条失败原因，给用户看的短句；没失败时是 null */
  error_message: string | null
  auto_retries_used: number
  created_at: string
  started_at: string | null
  completed_at: string | null
}

/**
 * 这道题的最后一次作答（详情按题带回）。
 *
 * `null` 就是「没答过」——刷新页面后前端只凭这一条区分已答与未答，
 * 不再依赖组件内存里的上一次提交结果。
 */
export interface QuizSetAttempt {
  /** 我当时写的答案 */
  user_answer: string
  /** 标准答案：提交接口答完就返回它，所以已作答的题不再藏 */
  correct_answer: string
  is_correct: boolean
  /** 第几次答这题（同题重做会累加） */
  attempt_number: number
  created_at: string
}

/** §2.2 题目：合表后只剩题干 / 答案 / 选项 / 难度（来源跟套卡走，不再逐题记） */
export interface QuizSetQuestion {
  id: string
  question: string
  difficulty: QuizDifficulty | null
  options: string[] | null
  latest_attempt: QuizSetAttempt | null
}

/** 按套统计：详情页顶部三格（题数 / 已做 / 正确率） */
export interface QuizSetStats {
  /** 这套一共几道题 */
  total: number
  /** 已经做过（至少答过一次）的题数 */
  attempted: number
  /** 其中答对过（以最后一次作答为准）的题数 */
  correct: number
  /** 0–1；没做过时是 0，不返回 NaN */
  accuracy: number
}

/** GET /quiz-sets/{id}：实体 + 题目列表 + 按套统计 */
export interface QuizSetDetail extends QuizSet {
  quizzes: QuizSetQuestion[]
  stats: QuizSetStats
}

/** POST /quiz-sets 的入参：数量 / 难度 / 来源（§4 只校验这三项 + notebook_id） */
export interface CreateQuizSetOptions {
  count: number
  difficulty: QuizDifficulty
  source: QuizSetSource
}

const DIFFICULTIES: readonly QuizDifficulty[] = ['easy', 'medium', 'hard']
const SOURCES: readonly QuizSetSource[] = ['material', 'past_exam']
const STATUSES: readonly QuizSetStatus[] = [
  'pending',
  'running',
  'completed',
  'partial',
  'failed',
  'interrupted',
]

function toCount(value: unknown): number {
  const parsed = Number(value)
  return Number.isFinite(parsed) && parsed > 0 ? Math.round(parsed) : 0
}

/**
 * 外部数据在边界处解析成类型：状态/枚举出现没见过的值时退回安全值，
 * 免得一张卡因为一个坏字段整块渲染不出来（列表里其他套卡还要看）。
 */
function toQuizSet(raw: Partial<QuizSet> & { id: string }): QuizSet {
  const status = STATUSES.includes(raw.status as QuizSetStatus)
    ? (raw.status as QuizSetStatus)
    : 'failed'
  const difficulty = DIFFICULTIES.includes(raw.difficulty as QuizDifficulty)
    ? (raw.difficulty as QuizDifficulty)
    : 'medium'
  return {
    id: raw.id,
    notebook_id: raw.notebook_id ?? '',
    title: raw.title ?? '',
    source: SOURCES.includes(raw.source as QuizSetSource)
      ? (raw.source as QuizSetSource)
      : 'material',
    difficulty,
    requested_count: toCount(raw.requested_count),
    generated_count: toCount(raw.generated_count),
    failed_count: toCount(raw.failed_count),
    status,
    origin: raw.origin === 'cloned' ? 'cloned' : 'generated',
    error_message: raw.error_message ?? null,
    auto_retries_used: toCount(raw.auto_retries_used),
    created_at: raw.created_at ?? '',
    started_at: raw.started_at ?? null,
    completed_at: raw.completed_at ?? null,
  }
}

/**
 * 作答记录是外部数据（库里的历史行）：形状不对就当没答过。
 * 退回答题表单比拿半个对象渲染出「第 undefined 次」要好。
 */
function toAttempt(raw: unknown): QuizSetAttempt | null {
  if (!raw || typeof raw !== 'object') {
    return null
  }
  const value = raw as Partial<QuizSetAttempt>
  return {
    user_answer: typeof value.user_answer === 'string' ? value.user_answer : '',
    correct_answer: typeof value.correct_answer === 'string' ? value.correct_answer : '',
    is_correct: value.is_correct === true,
    attempt_number: toCount(value.attempt_number),
    created_at: typeof value.created_at === 'string' ? value.created_at : '',
  }
}

function toQuestion(raw: Partial<QuizSetQuestion> & { id: string }): QuizSetQuestion {
  return {
    id: raw.id,
    question: raw.question ?? '',
    difficulty: raw.difficulty ?? null,
    options: Array.isArray(raw.options) && raw.options.length > 0 ? raw.options : null,
    latest_attempt: toAttempt(raw.latest_attempt),
  }
}

/**
 * 按套统计由后端算好（`services/quiz_set_service._set_stats`），四项一直都在。
 * 这里只把外部数字解析成类型，不补算：以前 accuracy 缺了就用 correct / attempted
 * 现算、total 缺了就用题目列表长度顶，等于把后端口径复制了一份，两边一改就打架。
 *
 * 缺任何一项都说明契约破了，直接抛错——详情页的加载失败分支会显示原因与重试入口，
 * 不会静默显示「0 题 / 0.0%」这种假数字。
 */
function toStats(raw: Record<string, unknown> | undefined): QuizSetStats {
  const total = Number(raw?.total)
  const attempted = Number(raw?.attempted)
  const correct = Number(raw?.correct)
  const accuracy = Number(raw?.accuracy)
  if (![total, attempted, correct, accuracy].every(Number.isFinite)) {
    throw new Error('试题集详情缺少 stats 字段（后端契约已破）')
  }
  // 百分数只在这里夹一次，页面拿到的一定是 0–1
  return { total, attempted, correct, accuracy: Math.min(1, Math.max(0, accuracy)) }
}

/** GET /quiz-sets?notebook_id= —— 产物区唯一数据源（后端按创建时间倒序） */
export async function listQuizSets(notebookId: string): Promise<QuizSet[]> {
  const { data } = await http.get<{ quiz_sets?: Partial<QuizSet>[] } | Partial<QuizSet>[]>(
    '/quiz-sets',
    { params: { notebook_id: notebookId } },
  )
  // 后端契约是 { quiz_sets: [] }；裸数组也认，省得形状差一层就整块空白
  const list = Array.isArray(data) ? data : (data.quiz_sets ?? [])
  return list.map((item) => toQuizSet(item as Partial<QuizSet> & { id: string }))
}

/** POST /quiz-sets —— 落库即返回 status=pending 的实体，前端立刻渲染灰卡 */
export async function createQuizSet(
  notebookId: string,
  options: CreateQuizSetOptions,
): Promise<QuizSet> {
  const { data } = await http.post<Partial<QuizSet> & { id: string }>('/quiz-sets', {
    notebook_id: notebookId,
    requested_count: options.count,
    difficulty: options.difficulty,
    source: options.source,
  })
  return toQuizSet(data)
}

/** GET /quiz-sets/{id} —— 详情（题目列表 + 按套统计） */
export async function getQuizSet(setId: string): Promise<QuizSetDetail> {
  const { data } = await http.get<Partial<QuizSetDetail> & { id: string }>(
    `/quiz-sets/${encodeURIComponent(setId)}`,
  )
  const quizzes = (data.quizzes ?? []).map((item) =>
    toQuestion(item as Partial<QuizSetQuestion> & { id: string }),
  )
  return {
    ...toQuizSet(data),
    quizzes,
    stats: toStats(data.stats as Record<string, unknown> | undefined),
  }
}

/** PATCH /quiz-sets/{id} —— 只改标题 */
export async function renameQuizSet(setId: string, title: string): Promise<QuizSet> {
  const { data } = await http.patch<Partial<QuizSet> & { id: string }>(
    `/quiz-sets/${encodeURIComponent(setId)}`,
    { title },
  )
  return toQuizSet(data)
}

/**
 * POST /quiz-sets/{id}/fill-failures —— 补全失败的题。
 *
 * 卡片的「补全」和「重试」是同一种动作：§4 只有这一个动作端点，
 * §3 里 partial / failed / interrupted 都是「再跑一次缺的那部分」，区别只在按钮文案。
 */
export async function fillQuizSetFailures(setId: string): Promise<QuizSet> {
  const { data } = await http.post<Partial<QuizSet> & { id: string }>(
    `/quiz-sets/${encodeURIComponent(setId)}/fill-failures`,
  )
  return toQuizSet(data)
}

/** POST /quiz-sets/{id}/duplicate —— 重练：复制题目成新套卡，不调 LLM */
export async function duplicateQuizSet(setId: string): Promise<QuizSet> {
  const { data } = await http.post<Partial<QuizSet> & { id: string }>(
    `/quiz-sets/${encodeURIComponent(setId)}/duplicate`,
  )
  return toQuizSet(data)
}

/** DELETE /quiz-sets/{id} → 204 */
export async function deleteQuizSet(setId: string): Promise<void> {
  await http.delete(`/quiz-sets/${encodeURIComponent(setId)}`)
}

/**
 * 套卡来源 → 老 submit 接口要的 quiz_type。
 *
 * §4：submit 的 `quiz_type` 参数保留兼容、内部不再按两表分支。
 * 合表后来源只存在于套卡上，所以做题时按套卡的 source 推出来。
 */
export function quizTypeOf(source: QuizSetSource): QuizType {
  return source === 'past_exam' ? 'past_exam_quiz' : 'material_quiz'
}
