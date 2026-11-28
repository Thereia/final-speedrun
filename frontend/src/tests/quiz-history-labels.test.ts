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
