import http from './index'

/**
 * 做题接口与共用枚举。
 *
 * 出题与列表已经搬到 `api/quiz-sets.ts`（试题集是唯一产物实体，见 docs/quiz-set-design.md）；
 * 这里只剩「提交一次作答」：§4 明确做题仍走
 * `POST /api/notebooks/{id}/quizzes/{qid}/submit`，`quiz_type` 参数保留兼容。
 */

/** 难度：后端只认这三个值，`null` 表示题目没标注难度 */
export type QuizDifficulty = 'easy' | 'medium' | 'hard'

/** 题目来源：课件题或试卷题（老 submit 的兼容参数） */
export type QuizType = 'material_quiz' | 'past_exam_quiz'

/**
 * 判卷状态（Q4，Q5c 起三态）：`pending` 还在判，`done` 有结论（对或错），
 * `failed` 没判出来（模型超时 / 坏 JSON / 429）。
 *
 * Q5c 起提交是异步的（落一行 pending 就返回），所以填空 / 简答**一开始就是
 * `pending`**：界面必须能画「正在判卷…」，而不是把 pending 当成 `failed`
 * 显示成「判卷失败」再给一个后端会 409 的「重判」按钮。
 *
 * 选择题仍当场判完（恒 `done`）。`failed` 的行不计入正确率（后端口径），界面必须说
 * 「判卷失败」而不是「答错了」。
 */
export type JudgeStatus = 'pending' | 'done' | 'failed'

/**
 * 判卷三档（Q5b，落库在 `user_quiz_history.judge_verdict`）：
 * `correct` / `partial` / `incorrect`，判卷失败时是 `null`。
 *
 * 界面按它分叉而不是按 `is_correct`：`partial` 落 `false`，展示上却是「小错」——
 * 既不该像判错那样念出参考答案，也不该像判对那样只有一句「答对了」。
 */
export type JudgeVerdict = 'correct' | 'partial' | 'incorrect'

export interface SubmitAnswerRequest {
  user_answer: string
  time_spent_seconds: number
  /** 选择题：点的第几项（0 起）。后端据此取 `options[index]` 当用户答案 */
  option_index?: number
}

/** 前端侧的提交参数：后端字段名留在这里，调用方只说「哪题、什么类型、写了什么、花了多久」 */
export interface SubmitAnswerArgs {
  quizType: QuizType
  answer: string
  timeSpentSeconds: number
  /**
   * 选择题：用户点的是第几项（0 起）。
   *
   * 带上它，后端按 `options[index]` 判（而不是拿这串文字去比）；省略时后端回退成
   * 文本比较。界面两样都给：`answer` 是选项原文（老后端仍能判），`optionIndex` 是
   * 下标（新后端按它判）。
   */
  optionIndex?: number
}

/** POST submit 的响应：注意 quiz 里的类型字段叫 `type`，不叫 `quiz_type` */
export interface SubmitAnswerResult {
  /** 判卷结论：还没判完（`pending`）或判卷失败时为 `null` */
  is_correct: boolean | null
  /** `pending` 正在判（Q5c：填空 / 简答提交就返回这一档）；`done` 有结论；`failed` 没判出来，可调 regrade 重判 */
  judge_status: JudgeStatus
  /** 三档；还没判完或判卷失败时是 `null`（没有三档里的任何一档） */
  judge_verdict: JudgeVerdict | null
  /**
   * 判卷理由（给学生看的那句话）。
   * 部分正确的简答题里带「部分正确：命中 2/3 条要点，缺：…」，界面原样显示。
   */
  judge_reason: string | null
  /**
   * 参考答案：**按 verdict 分叉**（Q5b §1.1）。
   * 选择题永远有；填空 / 简答只有判错才有——判对 / partial / 判卷失败都是 `null`。
   */
  correct_answer: string | null
  user_answer: string
  /** 这道题的第几次作答（同一题重复做会累加） */
  attempt_number: number
  quiz: {
    id: string
    type: QuizType
    question: string
    difficulty: QuizDifficulty | null
    options: string[] | null
    /**
     * 解析：只有**选择题**才有（填空题的 explanation 是出题时的评分要点，
     * 贴回页面等于泄题），与提交响应同一口径。
     */
    explanation?: string | null
  }
}

/** POST regrade 的响应：与提交响应里判卷那几项同名同义（Q5b 起也带答案） */
export interface RegradeResult {
  is_correct: boolean | null
  judge_status: JudgeStatus
  judge_verdict: JudgeVerdict | null
  judge_reason: string | null
  /** 重判成判错时给参考答案（「failed → incorrect → 给答案」这条路径） */
  correct_answer: string | null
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
  // 只有选择题会带下标；`undefined` 时整个字段不出现（后端走文本比较的回退分支）
  if (typeof args.optionIndex === 'number') {
    body.option_index = args.optionIndex
  }
  const { data } = await http.post<SubmitAnswerResult>(
    `/notebooks/${encodeURIComponent(notebookId)}/quizzes/${encodeURIComponent(quizId)}/submit`,
    body,
    { params: { quiz_type: args.quizType } },
  )
  return data
}

/**
 * POST /quiz-sets/{set_id}/quizzes/{quiz_id}/regrade —— 重判一道判卷失败或部分正确的题。
 *
 * 后端 claim-first：已判完或正在判卷时返回 **409**，题不属于这套 / 没有作答返回 404。
 * 两种都当错误抛给调用方：静默吞掉 409 会让用户以为按钮坏了（点了没反应）。
 */
export async function regradeQuizAnswer(setId: string, quizId: string): Promise<RegradeResult> {
  const { data } = await http.post<RegradeResult>(
    `/quiz-sets/${encodeURIComponent(setId)}/quizzes/${encodeURIComponent(quizId)}/regrade`,
  )
  return data
}
