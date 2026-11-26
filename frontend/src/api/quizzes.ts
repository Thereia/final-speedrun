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
    /** 解析：为什么这是正确答案（老题没有，Q1 起生成时存下来） */
    explanation?: string | null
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
