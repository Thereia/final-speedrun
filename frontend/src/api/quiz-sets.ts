import http from './index'
import type { ReferenceQuestion } from './files'
import type { JudgeStatus, JudgeVerdict, QuizDifficulty, QuizType } from './quizzes'

/**
 * 这套**允许哪些**题型。与 `QuizType`（老 submit 的 `material_quiz` 兼容参数）是
 * 两件事，别混：那个说的是「题从哪来」，这个说的是「出成什么样」。
 * Q4 起三种全放行（`short_answer` 走模型判卷）。
 */
export type QuizKind = 'single_choice' | 'fill_blank' | 'short_answer'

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
  /** 难度：Q1 起生成链路不再写它，**新卡恒 null**；老卡照旧有值 */
  difficulty: QuizDifficulty | null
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
  /**
   * 出题用的资料 id（Q2 §5）。卡片据此查「这份资料的清单是不是正在现场提炼」，
   * 有进度就把「已生成 0/5」换成「正在整理这份资料的知识点（1/3）」。
   */
  source_file_ids: string[]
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
  /**
   * 参考答案：**按 verdict 分叉**（Q5b）。
   *
   * 选择题与「填空 / 简答判错」才有值；判对 / partial / 判卷失败都是 `null`。
   * 后端在详情里就摘掉了，界面不该自己猜——它拿不到那个值。
   */
  correct_answer: string | null
  /** 判定结果：`null` = 这份作答还没有结论（判卷失败，见 judge_status） */
  is_correct: boolean | null
  /**
   * 判卷状态（Q4；Q5c 起三态）。
   *
   * 详情接口没承诺带它，所以这里可选：缺了按「有没有明确的对错」推导（见组件里
   * 的 judgeStatusOf）。带上它才能区分「答错」「正在判」与「没判出来」——三者的
   * `is_correct` 都不是真值，界面颜色与下一步却完全不同（红 / 灰 / 灰+重判）。
   */
  judge_status?: JudgeStatus | null
  /** 判卷理由（部分正确时带「部分正确：命中 2/3 条要点，缺：…」） */
  judge_reason?: string | null
  /** 三档（Q5b）：`partial` 要显示成黄色「小错」，不能画成红色的「答错了」 */
  judge_verdict?: JudgeVerdict | null
  /**
   * 这一行的判卷是不是「卡住了」（Q5c）。
   *
   * **由后端算**（`JUDGE_STALE_SECONDS` 只有后端一份）：`pending` 老过 60 秒就是
   * 那一轮已经死了，界面据此把「正在判卷…」换成「判卷可能卡住了」+「重判」，轮询
   * 也据此停下。前端不自己算——两处各一份阈值，改一处另一处不会跟着改。
   *
   * 可选：老后端没有这一项，缺了当 `false`（=「还在判」）。
   */
  stale?: boolean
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
  /**
   * 这道题的**实际题型**（`quizzes.quiz_type`，Q4 起落列）。
   *
   * 界面按它渲染作答控件。以前靠 `options.length > 0` 猜，但填空和简答都是
   * `options IS NULL`，猜不出来（spec-q4 §0.1）。
   *
   * `null` = 后端没给或给了没见过的值：此时退回旧的「有选项 = 选择题」推断，
   * 一个坏字段不该让整页空白（见 toQuestion）。
   */
  quiz_type: QuizKind | null
  /**
   * 这道题在套卡里的**绝对位置**（后端 `quizzes.slot`，0 起）。
   *
   * 题型按 `slot % quiz_types.length` 轮转，所以它是「这题为什么是选择题」的唯一
   * 依据。界面不显示它；标成可选是因为后端列本身可空（回滚到 R2 后插入的老行
   * 没有位置），别处引用时按 null 处理，不要编一个 0。
   */
  slot?: number | null
  /**
   * 解析：**只在已作答时**有值（后端口径，与最新一次作答同时给）。
   * 作答前给解析等于泄题，所以它跟 `latest_attempt` 一起出现。
   */
  explanation?: string | null
  latest_attempt: QuizSetAttempt | null
  /**
   * 这题考的是哪个知识点（`quiz_set_knowledge_points.id`）。
   * 老套卡与知识点提炼失败时是 null，题目照样能做。
   */
  knowledge_point_id: string | null
  /**
   * 出处的页码（`quizzes.source_pages`）：课件题是「来自第 3 页」，老试卷卡同理。
   *
   * S5 删掉了「第 3 题（第 2 问）」那一级：试卷不再出题，题目行上那两个指针列随之
   * 下线，老卡的引用退化为页码（它们的题本来也都是按页出的，页码其实更准）。
   */
  source_pages?: (number | null)[]
}

/** 按套统计：详情页顶部三格数字（题数 / 已做 / 正确率）+ 判卷提示 */
export interface QuizSetStats {
  /** 这套一共几道题 */
  total: number
  /** 已经做过（**至少判出过一次结论**）的题数 */
  attempted: number
  /** 其中答对过（以最后一次已判的作答为准）的题数 */
  correct: number
  /** 0–1；没做过时是 0，不返回 NaN */
  accuracy: number
  /**
   * 最后一作答**正在判**的题数（Q5c §1.4）。
   *
   * 与 `unjudged` 分开：合成一个数的话，每次提交都会把正常在飞的那 2–10 秒闪成
   * 一次「未判」警报。它们都不进正确率的分子分母。
   */
  judging: number
  /**
   * 最后一作答**没有结论、也没有人在判它**的题数（判卷失败或滞留 pending）。
   *
   * 这些题**不进**正确率的分子分母（spec-q4 §5）：不把它们说出来，
   * 「答了 5 题、3 题判卷失败」会显示成「正确率 2/2 = 100%」，用户读成「全对」。
   */
  unjudged: number
}

/**
 * 一个知识点（§3.3 的 `quiz_set_knowledge_points` 行）。
 *
 * `page` 跟着数据走但界面不显示：§5 明确「不显示页码角标」，
 * 页码只用来给后端口径对齐，前端不拿它当卖点。
 */
export interface QuizSetKnowledgePoint {
  id: string
  file_id: string
  page: number | null
  /** 章节提示，后端判断不出来时给「未标注」 */
  chapter: string
  /** 知识点短语（不超过 15 字） */
  point: string
  /** 笔记本级知识点那一行；老知识点没有它（null），参考题也就永远为空 */
  point_id?: string | null
  /** S5：这个点以前考过的真题（只读参考，不参与出题） */
  reference_questions?: ReferenceQuestion[]
}

/** GET /quiz-sets/{id}：实体 + 题目列表 + 按套统计 + 这套覆盖的知识点 */
export interface QuizSetDetail extends QuizSet {
  quizzes: QuizSetQuestion[]
  stats: QuizSetStats
  knowledge_points: QuizSetKnowledgePoint[]
}

/**
 * POST /quiz-sets 的入参：数量 + 题型 + 可选的范围。
 *
 * **没有「来源」**（S5）：出题只有课件一条路。试卷切成题之后挂到知识点上当参考题，
 * 不参与生成；`source` 这个词现在只活在读侧（老卡的 `quizSet.source` 决定做题时提交
 * 哪个 `quiz_type`）。
 *
 * `fileIds` 省略表示「这次用全部可用课件」——契约里省略与空数组同义，所以这里只留
 * 一种写法：要限定范围就传非空数组，其余情况一律不传（见 createQuizSet）。
 */
export interface CreateQuizSetOptions {
  count: number
  /**
   * 这套**允许**哪些题型（至少一项）。省略 = 两种都允许（与后端默认一致）。
   * Q1 把难度整条删了：请求里没有 `difficulty`，多说一句「适中」也是假信息。
   */
  quizTypes?: QuizKind[]
  /** 这次出题用哪几份资料；不传 = 全部可用资料 */
  fileIds?: string[]
  /** 可选方向（如「第 3 章 LR 分析」）；不传 = 按整份资料覆盖 */
  topic?: string
}

const SOURCES: readonly QuizSetSource[] = ['material', 'past_exam']
const KINDS: readonly QuizKind[] = ['single_choice', 'fill_blank', 'short_answer']
const VERDICTS: readonly JudgeVerdict[] = ['correct', 'partial', 'incorrect']
/** 判卷三态（Q5c）：`pending` 是「正在判」，不是失败 */
const JUDGE_STATUSES: readonly JudgeStatus[] = ['pending', 'done', 'failed']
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
  // 未知/缺失的难度收敛成 null：兜底成 'medium' 会让每张新卡都显示「中等」，
  // 那是纯粹的假信息（§5.4）
  const difficulty = ['easy', 'medium', 'hard'].includes(raw.difficulty as string)
    ? (raw.difficulty as QuizDifficulty)
    : null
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
    // 缺字段时收敛成空数组：卡片按它决定要不要查提炼进度，
    // 老后端没有这一列时就是「不查」，不是「查一个 undefined」
    source_file_ids: Array.isArray(raw.source_file_ids)
      ? raw.source_file_ids.filter((id): id is string => typeof id === 'string')
      : [],
  }
}

/**
 * 作答记录是外部数据（库里的历史行）：形状不对就当没答过。
 * 退回答题表单比拿半个对象渲染出「第 undefined 次」要好。
 *
 * `is_correct` 保留 `null`：简答题判卷失败时库里就是 NULL，把它收敛成 false 会让
 * 界面画一个红色的「答错了」，而真相是「还没判出来」。
 *
 * `correct_answer` 也保留 `null`（Q5b）：那是后端按 verdict 摘掉的结果，兜成空串
 * 会让界面渲染出一行「标准答案：（空白）」——那比不给更糟。
 */
function toAttempt(raw: unknown): QuizSetAttempt | null {
  if (!raw || typeof raw !== 'object') {
    return null
  }
  const value = raw as Partial<QuizSetAttempt>
  return {
    user_answer: typeof value.user_answer === 'string' ? value.user_answer : '',
    correct_answer: typeof value.correct_answer === 'string' ? value.correct_answer : null,
    is_correct: typeof value.is_correct === 'boolean' ? value.is_correct : null,
    judge_status: JUDGE_STATUSES.includes(value.judge_status as JudgeStatus)
      ? (value.judge_status as JudgeStatus)
      : null,
    judge_verdict: VERDICTS.includes(value.judge_verdict as JudgeVerdict)
      ? (value.judge_verdict as JudgeVerdict)
      : null,
    judge_reason:
      typeof value.judge_reason === 'string' && value.judge_reason.trim()
        ? value.judge_reason
        : null,
    // 滞留是后端算的布尔：形状不对（老后端没有）一律当「还在判」，不猜一个 true
    stale: value.stale === true,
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
    // 题型是外部数据的枚举：没见过的值收敛成 null（组件据此退回「有选项 = 选择题」），
    // 但不抛错——一个坏字段不该让整页题目都渲染不出来
    quiz_type: KINDS.includes(raw.quiz_type as QuizKind) ? (raw.quiz_type as QuizKind) : null,
    // 位置是取证字段，不是展示字段：只做「是不是整数」这一层解析，
    // null / 缺字段都按 null（老行没有位置，编个 0 会让轮转看起来对得上）
    slot:
      typeof raw.slot === 'number' && Number.isFinite(raw.slot) ? Math.trunc(raw.slot) : null,
    explanation:
      typeof raw.explanation === 'string' && raw.explanation.trim()
        ? raw.explanation
        : null,
    latest_attempt: toAttempt(raw.latest_attempt),
    knowledge_point_id:
      typeof raw.knowledge_point_id === 'string' && raw.knowledge_point_id
        ? raw.knowledge_point_id
        : null,
  }
}

/**
 * 知识点是**增强**字段，缺了不抛错（与下面的 toStats 相反，理由是两回事）：
 *
 * - stats 是页面主数字，缺了补个安全值就会显示「0 题 / 0.0%」这种假结论，
 *   用户看不出契约破了，所以宁可直接报错；
 * - 知识点只多出一块清单和每题一行小字，老套卡本来就没有它（迁移 018 明确不回填）。
 *   缺字段时整块不渲染，只是少了个提示，题目照样能做——为它抛错会把整页打成白屏。
 *
 * 形状不对的条目直接跳过：宁可少列一个短语，也不显示一个空短语或「未标注」占位。
 */
function toKnowledgePoints(raw: unknown): QuizSetKnowledgePoint[] {
  if (!Array.isArray(raw)) {
    return []
  }
  const points: QuizSetKnowledgePoint[] = []
  for (const item of raw) {
    if (!item || typeof item !== 'object') {
      continue
    }
    const value = item as Partial<QuizSetKnowledgePoint>
    const point = typeof value.point === 'string' ? value.point.trim() : ''
    if (!value.id || !point) {
      continue
    }
    const page =
      typeof value.page === 'number' && Number.isFinite(value.page) ? Math.round(value.page) : null
    const chapter = typeof value.chapter === 'string' ? value.chapter.trim() : ''
    points.push({
      id: value.id,
      file_id: typeof value.file_id === 'string' ? value.file_id : '',
      // DOCX 没有页码（后端给 null）：别让 Number(null) === 0 编出一个「第 0 页」
      page,
      chapter: chapter || '未标注',
      point,
      point_id: typeof value.point_id === 'string' && value.point_id ? value.point_id : null,
      // 参考题是增强字段（老知识点没有）：形状不对就当没有，不编一条假真题出来
      reference_questions: toReferenceQuestions(value.reference_questions),
    })
  }
  return points
}

/**
 * 参考题是外部数据（题库里的行）：题号不是整数就跳过那一条。
 *
 * 不抛错：一份老库没有这个字段是常态（迁移不回填），为它把整页打成白屏不值得。
 * 也不补默认题号——「第 0 题」这种编出来的引用比没有更糟。
 */
export function toReferenceQuestions(raw: unknown): ReferenceQuestion[] {
  if (!Array.isArray(raw)) {
    return []
  }
  const questions: ReferenceQuestion[] = []
  for (const item of raw) {
    if (!item || typeof item !== 'object') {
      continue
    }
    const value = item as Partial<ReferenceQuestion>
    const number = Number(value.number)
    const subNumber = Number(value.sub_number ?? 0)
    if (!Number.isFinite(number) || !Number.isFinite(subNumber)) {
      continue
    }
    questions.push({
      number: Math.trunc(number),
      sub_number: Math.max(0, Math.trunc(subNumber)),
      page_from:
        typeof value.page_from === 'number' && Number.isFinite(value.page_from)
          ? Math.trunc(value.page_from)
          : null,
      file_name: typeof value.file_name === 'string' && value.file_name ? value.file_name : null,
    })
  }
  return questions
}

/**
 * 按套统计由后端算好（`services/quiz_set_service._set_stats`），四项一直都在。
 * 这里只把外部数字解析成类型，不补算：以前 accuracy 缺了就用 correct / attempted
 * 现算、total 缺了就用题目列表长度顶，等于把后端口径复制了一份，两边一改就打架。
 *
 * 缺任何一项都说明契约破了，直接抛错——详情页的加载失败分支会显示原因与重试入口，
 * 不会静默显示「0 题 / 0.0%」这种假数字。
 *
 * `unjudged` 与 `judging`（Q4 / Q5c）**在这条规则之外**：老后端没有它们，缺了就按 0
 * （=「没有判卷中 / 未判的题」，与老口径一致）。为它们抛错会让整套卡在老后端上打
 * 不开，而它们只影响一行提示的显示。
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
  return {
    total,
    attempted,
    correct,
    accuracy: Math.min(1, Math.max(0, accuracy)),
    judging: toCount(raw?.judging),
    unjudged: toCount(raw?.unjudged),
  }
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

/**
 * POST /quiz-sets —— 落库即返回 status=pending 的实体，前端立刻渲染灰卡。
 *
 * 请求体只带「用户真的指定了范围」的两个字段：
 * - `file_ids` 只在给了非空数组时出现（契约：省略或空数组都等于「全部已启用课件」，
 *   那就干脆省略——省掉的空数组不会被日志或抓包误读成「一份都没选」，
 *   后端也走它自己的默认路径，表单打开之后才启用的文件同样算进来）；
 * - `topic` 只在非空时出现（留空就是按整份资料覆盖，传空串是另一种意思，别赌）。
 */
export async function createQuizSet(
  notebookId: string,
  options: CreateQuizSetOptions,
): Promise<QuizSet> {
  const topic = options.topic?.trim()
  const fileIds = options.fileIds ?? []
  // 空列表后端会 400（「至少选一种题型」），所以本地就不发；undefined 交给后端默认
  const quizTypes =
    options.quizTypes && options.quizTypes.length > 0 ? options.quizTypes : undefined
  const { data } = await http.post<Partial<QuizSet> & { id: string }>('/quiz-sets', {
    notebook_id: notebookId,
    requested_count: options.count,
    ...(quizTypes ? { quiz_types: quizTypes } : {}),
    ...(fileIds.length > 0 ? { file_ids: fileIds } : {}),
    ...(topic ? { topic } : {}),
  })
  return toQuizSet(data)
}

/** GET /quiz-sets/{id} —— 详情（题目列表 + 按套统计 + 知识点清单） */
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
    knowledge_points: toKnowledgePoints(data.knowledge_points),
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
