// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import UserQuizHistory from '../pages/UserQuizHistory.vue'

/**
 * H4（`docs/spec-q1-quiz-redesign.md` §12.1）：难度删掉以后，新题的 `difficulty`
 * 是 NULL，后端按 `row["difficulty"] or "unknown"` 把它落进 `"unknown"` 桶。
 * 页面自己那份 `difficultyLabel` 原来没有这一项，会原样显示英文 `unknown`。
 *
 * 只钉这一句文案：难度维度本身不下掉（§15），筛选项对新题无效这条也接受。
 */

function reply(body: unknown): Response {
  return { ok: true, json: async () => body } as unknown as Response
}

afterEach(() => {
  vi.unstubAllGlobals()
  document.body.innerHTML = ''
})

describe('我的做题：难度文案', () => {
  it('by_difficulty 的 unknown 桶显示「未标注」，不是英文 unknown', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        reply({
          summary: {
            total_attempts: 3,
            unique_quizzes: 3,
            total_correct: 1,
            overall_accuracy: 0.333,
            by_difficulty: {
              unknown: {
                total_attempts: 3,
                unique_quizzes: 3,
                correct: 1,
                accuracy: 0.333,
              },
            },
          },
          history: [],
          pagination: { total: 0, limit: 20, offset: 0 },
        }),
      ),
    )
    setActivePinia(createPinia())

    const wrapper = mount(UserQuizHistory, {
      global: { plugins: [createPinia()] },
    })
    await flushPromises()

    const labels = wrapper.findAll('.difficulty-level').map((node) => node.text())
    expect(labels).toEqual(['未标注'])
    expect(wrapper.text()).not.toContain('unknown')
  })
})

/**
 * Q4（`docs/spec-q4-short-answer.md` §5）：正确率只算已判出的题，所以「100%」可能只是
 * 「已判的 2 题全对」。不把未判的题数说出来，用户会读成「我全对了」。
 */
describe('我的做题：未判的题数', () => {
  function stubSummary(patch: Record<string, unknown>): void {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        reply({
          summary: {
            total_attempts: 5,
            unique_quizzes: 5,
            total_correct: 2,
            overall_accuracy: 1,
            by_difficulty: {},
            ...patch,
          },
          history: [],
          pagination: { total: 0, limit: 20, offset: 0 },
        }),
      ),
    )
    setActivePinia(createPinia())
  }

  async function mountPage() {
    const wrapper = mount(UserQuizHistory, { global: { plugins: [createPinia()] } })
    await flushPromises()
    return wrapper
  }

  it('unjudged_quizzes > 0 时在总体正确率旁边写「N 题未判」', async () => {
    stubSummary({ unjudged_quizzes: 3 })
    const wrapper = await mountPage()

    expect(wrapper.text()).toContain('100.0%')
    const notice = wrapper.get('[data-stat="unjudged"]')
    expect(notice.text()).toContain('3 题未判')
    // 说清它没进分母，不是「答错了 3 题」
    expect(notice.text()).toContain('未计入正确率')
  })

  it('0 与「后端没给这个字段」都不显示任何未判字样', async () => {
    stubSummary({ unjudged_quizzes: 0 })
    expect((await mountPage()).find('[data-stat="unjudged"]').exists()).toBe(false)

    // 老后端没有这一项：就当没有未判的题，不能编一个数字出来
    stubSummary({})
    expect((await mountPage()).find('[data-stat="unjudged"]').exists()).toBe(false)
  })
})

/**
 * Q5b（`docs/archive/spec-q5b-judge-display.md` §1.2 第三个出口）：历史列表按 verdict 分叉。
 *
 * 判对的填空 / 简答 `correct_answer` 是 `null`，表里那一块「标准答案」整块不出现；
 * partial 显示成黄色「小错」，不是红色的「错」。
 */
describe('我的做题：历史表的答案分叉', () => {
  function record(patch: Record<string, unknown>): Record<string, unknown> {
    return {
      quiz_id: 'q-1',
      type: 'material_quiz',
      question: '从提交到完成所用的时间叫什么？',
      difficulty: null,
      is_correct: false,
      judge_verdict: 'incorrect',
      user_answer: '响应时间',
      correct_answer: '周转时间',
      time_spent_seconds: 3,
      attempt_number: 1,
      created_at: '2026-11-28T10:00:00Z',
      notebook_id: 'nb-1',
      ...patch,
    }
  }

  function stubHistory(history: Record<string, unknown>[]): void {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        reply({
          summary: {
            total_attempts: history.length,
            unique_quizzes: 1,
            total_correct: 0,
            overall_accuracy: 0,
            by_difficulty: {},
          },
          history,
          pagination: { total: history.length, limit: 20, offset: 0 },
        }),
      ),
    )
    setActivePinia(createPinia())
  }

  async function mountPage() {
    const wrapper = mount(UserQuizHistory, { global: { plugins: [createPinia()] } })
    await flushPromises()
    return wrapper
  }

  it('判对的填空不显示标准答案，判错的显示；展开后每条各按自己的 verdict', async () => {
    stubHistory([
      // 同题两次：第一次判错（有答案），第二次判对（没答案）
      record({ attempt_number: 1 }),
      record({
        attempt_number: 2,
        is_correct: true,
        judge_verdict: 'correct',
        user_answer: '周转时间',
        correct_answer: null,
      }),
    ])
    const wrapper = await mountPage()

    // 主行显示最后一次（判对）
    expect(wrapper.get('.result-cell').text()).toBe('✓ 对')

    await wrapper.get('.btn-expand').trigger('click')
    const attempts = wrapper.findAll('.attempt-item')
    expect(attempts).toHaveLength(2)
    // 表里按新旧倒序排：第一条是第 2 次（判对，没答案），第二条是第 1 次（判错，有答案）
    expect(attempts[0]!.text()).not.toContain('标准答案')
    expect(attempts[0]!.text()).toContain('我的答案')
    expect(attempts[1]!.text()).toContain('标准答案')
    expect(attempts[1]!.text()).toContain('周转时间')
  })

  it('partial 显示成黄色「小错」，不是「错」', async () => {
    stubHistory([
      record({
        is_correct: false,
        judge_verdict: 'partial',
        correct_answer: null,
        attempt_number: 1,
      }),
    ])
    const wrapper = await mountPage()

    const cell = wrapper.get('.result-cell')
    expect(cell.text()).toBe('◐ 小错')
    expect(cell.find('.partial').exists()).toBe(true)
    expect(cell.find('.incorrect').exists()).toBe(false)
  })
})
