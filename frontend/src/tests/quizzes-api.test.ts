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
        judge_reason: '判卷失败，可点重判',
        correct_answer: '要点一\n要点二',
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
      { user_answer: '我的答案', time_spent_seconds: 12 },
      { params: { quiz_type: 'material_quiz' } },
    )
    // null 必须活着回到调用方：收敛成 false 会让界面报一个不存在的「答错了」
    expect(result.is_correct).toBeNull()
    expect(result.judge_status).toBe('failed')
    expect(result.judge_reason).toBe('判卷失败，可点重判')
  })
})

describe('POST 重判', () => {
  it('走 /quiz-sets/{set}/quizzes/{qid}/regrade，读判卷三件套', async () => {
    http.post.mockResolvedValue({
      data: { is_correct: true, judge_status: 'done', judge_reason: '命中全部要点' },
    })

    const result = await regradeQuizAnswer('set-1', 'q-1')

    expect(http.post).toHaveBeenCalledWith('/quiz-sets/set-1/quizzes/q-1/regrade')
    expect(result).toEqual({
      is_correct: true,
      judge_status: 'done',
      judge_reason: '命中全部要点',
    })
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
