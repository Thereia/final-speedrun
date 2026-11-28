import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

/**
 * 做题接口（提交 / 重判）的形状测试。
 *
 * Q4 起提交响应多了判卷三件套（`is_correct` 可为 null、`judge_status`、`judge_reason`），
 * 重判是一个新端点。路径、参数名、字段名换一个，页面就会在真机上出岔子，所以钉在这里
 * （与 quiz-sets-api.test.ts 同一套写法：只 mock http，不碰 axios）。
 */
const http = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  patch: vi.fn(),
  delete: vi.fn(),
}))

vi.mock('../api/index', () => ({ default: http }))

import { regradeQuizAnswer, submitQuizAnswer } from '../api/quizzes'

beforeEach(() => {
  vi.clearAllMocks()
})

afterEach(() => {
  vi.resetAllMocks()
})

describe('POST 提交作答', () => {
  it('带 quiz_type 参数；判卷失败时 is_correct 是 null，judge_status 是 failed', async () => {
    http.post.mockResolvedValue({
      data: {
        is_correct: null,
        judge_status: 'failed',
        judge_verdict: null,
        judge_reason: '判卷失败，可点重判',
        // 判卷失败没有结论，参考答案也不给（Q5b）
        correct_answer: null,
        user_answer: '我的答案',
        attempt_number: 1,
        quiz: {
          id: 'q-1',
          type: 'material_quiz',
          question: '题干',
          difficulty: null,
          options: null,
        },
      },
    })

    const result = await submitQuizAnswer('nb-1', 'q-1', {
      quizType: 'material_quiz',
      answer: '我的答案',
      timeSpentSeconds: 12,
    })

    expect(http.post).toHaveBeenCalledWith(
      '/notebooks/nb-1/quizzes/q-1/submit',
      // 没给下标时整个字段不出现：后端走文本比较的回退分支
      { user_answer: '我的答案', time_spent_seconds: 12 },
      { params: { quiz_type: 'material_quiz' } },
    )
    // null 必须活着回到调用方：收敛成 false 会让界面报一个不存在的「答错了」
    expect(result.is_correct).toBeNull()
    expect(result.judge_status).toBe('failed')
    expect(result.judge_verdict).toBeNull()
    expect(result.correct_answer).toBeNull()
    expect(result.judge_reason).toBe('判卷失败，可点重判')
  })

  it('选择题带 option_index（Q5b §4）：正文里同时给选项原文与下标', async () => {
    http.post.mockResolvedValue({
      data: {
        is_correct: true,
        judge_status: 'done',
        judge_verdict: 'correct',
        judge_reason: null,
        correct_answer: '20%',
        user_answer: 'B. 20%',
        attempt_number: 1,
        quiz: {
          id: 'q-1',
          type: 'material_quiz',
          question: '命中率是多少？',
          difficulty: null,
          options: ['A. 10%', 'B. 20%'],
          explanation: '10/50 = 20%。',
        },
      },
    })

    const result = await submitQuizAnswer('nb-1', 'q-1', {
      quizType: 'material_quiz',
      answer: 'B. 20%',
      timeSpentSeconds: 4,
      optionIndex: 1,
    })

    expect(http.post).toHaveBeenCalledWith(
      '/notebooks/nb-1/quizzes/q-1/submit',
      { user_answer: 'B. 20%', time_spent_seconds: 4, option_index: 1 },
      { params: { quiz_type: 'material_quiz' } },
    )
    expect(result.judge_verdict).toBe('correct')
    expect(result.quiz.explanation).toBe('10/50 = 20%。')
  })
})

describe('POST 重判', () => {
  it('走 /quiz-sets/{set}/quizzes/{qid}/regrade，读判卷三件套', async () => {
    http.post.mockResolvedValue({
      data: {
        is_correct: true,
        judge_status: 'done',
        judge_verdict: 'correct',
        judge_reason: '命中全部要点',
        correct_answer: null,
      },
    })

    const result = await regradeQuizAnswer('set-1', 'q-1')

    expect(http.post).toHaveBeenCalledWith('/quiz-sets/set-1/quizzes/q-1/regrade')
    expect(result).toEqual({
      is_correct: true,
      judge_status: 'done',
      judge_verdict: 'correct',
      judge_reason: '命中全部要点',
      correct_answer: null,
    })
  })

  it('重判成判错时带回参考答案（Q5b 第四个出口）', async () => {
    http.post.mockResolvedValue({
      data: {
        is_correct: false,
        judge_status: 'done',
        judge_verdict: 'incorrect',
        judge_reason: '答的是响应时间',
        correct_answer: '周转时间',
      },
    })

    const result = await regradeQuizAnswer('set-1', 'q-1')

    expect(result.judge_verdict).toBe('incorrect')
    expect(result.correct_answer).toBe('周转时间')
  })

  it('409 / 404 一律当错误抛出：调用方要能把那句话显示给用户', async () => {
    http.post.mockRejectedValueOnce(new Error('这道题已经判完了，无需重判'))
    await expect(regradeQuizAnswer('set-1', 'q-1')).rejects.toThrow('已经判完了')

    http.post.mockRejectedValueOnce(new Error('题目不属于这套试题集'))
    await expect(regradeQuizAnswer('set-1', 'q-1')).rejects.toThrow('不属于这套')
  })

  it('id 做 URL 编码，不把特殊字符拼进路径', async () => {
    http.post.mockResolvedValue({
      data: { is_correct: true, judge_status: 'done', judge_reason: null },
    })

    await regradeQuizAnswer('a/b', 'c d')

    expect(http.post).toHaveBeenCalledWith('/quiz-sets/a%2Fb/quizzes/c%20d/regrade')
  })
})
