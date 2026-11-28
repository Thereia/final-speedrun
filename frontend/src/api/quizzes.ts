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
 * 判卷状态（Q4）：`done` 有结论（对或错），`failed` 没判出来（模型超时 / 坏 JSON / 429）。
 *
 * 简答题才是真两态；选择题与填空题是文本比较，恒 `done`。
 * `failed` 的行不计入正确率（后端口径），界面必须说「未判」而不是「答错了」。
 */
export type JudgeStatus = 'done' | 'failed'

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
  /** 判卷结论：简答题判卷失败时是 `null`（此时 `judge_status === 'failed'`） */
  is_correct: boolean | null
  /** `done` 有结论；`failed` 没判出来，可调 regrade 重判 */
  judge_status: JudgeStatus
  /**
   * 判卷理由（给学生看的一句话）。
   * 部分正确的简答题里带「部分正确：命中 2/3 条要点，缺：…」，界面原样显示。
   */
  judge_reason: string | null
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
    /** 解析：为什么这是正确答案（老题没有，Q1 起生成时存下来） */
    explanation?: string | null
  }
}

/** POST regrade 的响应：只有判卷那三个字段，与提交响应里的同名同义 */
export interface RegradeResult {
  is_correct: boolean | null
  judge_status: JudgeStatus
  judge_reason: string | null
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

/**
 * POST /quiz-sets/{set_id}/quizzes/{quiz_id}/regrade —— 重判一道判卷失败的简答题。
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
