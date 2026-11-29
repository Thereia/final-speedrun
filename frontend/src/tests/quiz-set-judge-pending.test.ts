// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'

/**
 * Q5c（`docs/archive/spec-q5c-async-judge.md` §6.5）：前端四条验收 #18–#21。
 *
 * 这一批冲的是「面板不会换」——v1 最大的洞。组件只在 setup 读一次
 * `latest_attempt`，父页 `:key="question.id"` 在作答前后不变，所以 attempt 变了
 * 组件不会重建；没有同步的 watch，面板就**永久**停在「正在判卷…」。
 *
 * 定时器只替 `setInterval` / `clearInterval`：`flushPromises()` 自己用的是
 * `setTimeout`，把它也替掉，等待就要靠手动推进，测试会变成测定时器而不是测行为。
 */

const quizSetsApi = vi.hoisted(() => ({
  getQuizSet: vi.fn(),
  renameQuizSet: vi.fn(),
}))
const quizzesApi = vi.hoisted(() => ({
  submitQuizAnswer: vi.fn(),
  regradeQuizAnswer: vi.fn(),
}))

vi.mock('../api/quiz-sets', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/quiz-sets')>()),
  ...quizSetsApi,
}))
vi.mock('../api/quizzes', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/quizzes')>()),
  ...quizzesApi,
}))

import QuizSetDetail from '../pages/QuizSetDetail.vue'
import QuizSetQuestion from '../components/QuizSetQuestion.vue'
import { routes } from '../router'
import { QUIZ_SET_POLL_INTERVAL_MS } from '../stores/quizSets'
import type {
  QuizSetAttempt,
  QuizSetDetail as QuizSetDetailData,
  QuizSetQuestion as QuizSetQuestionModel,
} from '../api/quiz-sets'

const FILL: QuizSetQuestionModel = {
  id: 'q-fill',
  quiz_type: 'fill_blank',
  question: '进程调度里让平均等待时间最小的算法是？',
  difficulty: 'medium',
  options: null,
  latest_attempt: null,
  knowledge_point_id: null,
}

/** 详情：一道填空题，带不带「最后一次作答」由用例决定 */
function detail(attempt: QuizSetAttempt | null, patch: Partial<QuizSetDetailData> = {}) {
  const base: QuizSetDetailData = {
    id: 'set-1',
    notebook_id: 'nb-1',
    title: '课件自测 · 11-28 20:00',
    source: 'material',
    difficulty: 'medium',
    requested_count: 1,
    generated_count: 1,
    failed_count: 0,
    status: 'completed',
    origin: 'generated',
    error_message: null,
    auto_retries_used: 0,
    created_at: '2026-11-28T12:00:00Z',
    started_at: '2026-11-28T12:00:00Z',
    completed_at: '2026-11-28T12:01:00Z',
    quizzes: [{ ...FILL, latest_attempt: attempt }],
    // 判卷中不进分母：attempted 仍是 0（Q5c §1.2）
    stats: { total: 1, attempted: 0, correct: 0, accuracy: 0, judging: 1, unjudged: 0 },
    knowledge_points: [],
    source_file_ids: [],
  }
  return { ...base, ...patch }
}

function attempt(patch: Partial<QuizSetAttempt> = {}): QuizSetAttempt {
  return {
    user_answer: '短作业优先',
    correct_answer: null,
    is_correct: null,
    judge_status: 'pending',
    judge_verdict: null,
    judge_reason: null,
    stale: false,
    attempt_number: 1,
    created_at: '2026-11-28T12:02:00Z',
    ...patch,
  }
}

/** 判完的那一条：答错了，所以给参考答案 */
function doneAttempt(): QuizSetAttempt {
  return attempt({
    judge_status: 'done',
    is_correct: false,
    judge_verdict: 'incorrect',
    judge_reason: '答的是响应时间，那是另一个概念',
    correct_answer: '短作业优先',
  })
}

async function mountPage() {
  const router = createRouter({ history: createMemoryHistory(), routes })
  const wrapper = mount(QuizSetDetail, {
    props: { id: 'set-1' },
    global: { plugins: [router] },
  })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  vi.clearAllMocks()
  quizzesApi.regradeQuizAnswer.mockReset()
  // 只替间隔定时器：`flushPromises()` 用的是 setTimeout，替掉它就没法等了
  vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
})

afterEach(() => {
  vi.useRealTimers()
})

describe('Q5c #18：轮询把判卷结论带回来后，面板真的换掉', () => {
  it('先画「正在判卷…」，轮询拿到 done 的 attempt 后面板换成结果', async () => {
    quizSetsApi.getQuizSet.mockResolvedValueOnce(detail(attempt()))
    const wrapper = await mountPage()

    const question = wrapper.findAll('.quiz-set-question')[0]!
    // 首屏：提交过的题是 pending 快照，界面必须说「正在判卷」，不能退回表单
    expect(question.get('.quiz-set-question__verdict').text()).toBe('正在判卷…')
    expect(question.find('.quiz-set-question__form').exists()).toBe(false)
    expect(question.find('.quiz-set-question__again').exists()).toBe(false)

    // 后台判完了：轮询回来的详情带着 done 的那一次
    quizSetsApi.getQuizSet.mockResolvedValue(
      detail(doneAttempt(), {
        stats: { total: 1, attempted: 1, correct: 0, accuracy: 0, judging: 0, unjudged: 0 },
      }),
    )
    await vi.advanceTimersByTimeAsync(QUIZ_SET_POLL_INTERVAL_MS)
    await flushPromises()

    // 父页 `:key="question.id"` 没变（题还是那题），面板仍必须换
    const after = wrapper.findAll('.quiz-set-question')[0]!
    expect(after.get('.quiz-set-question__verdict').text()).toBe('✗ 答错了')
    expect(after.get('.quiz-set-question__result').attributes('data-judge-status')).toBe('done')
    expect(after.get('.quiz-set-question__facts').text()).toContain('短作业优先')
    expect(after.get('.quiz-set-question__reason').text()).toContain('响应时间')
    // 判错不给「重判」；答案已经给了
    expect(after.find('.quiz-set-question__regrade').exists()).toBe(false)
  })

  it('轮询期间用户点了「再答一次」→ 不会被旧结果顶掉', async () => {
    quizSetsApi.getQuizSet.mockResolvedValueOnce(
      detail(attempt({ judge_status: 'failed', is_correct: null, stale: true })),
    )
    const wrapper = await mountPage()

    const question = wrapper.findAll('.quiz-set-question')[0]!
    expect(question.get('.quiz-set-question__verdict').text()).toBe('判卷失败')
    await question.get('.quiz-set-question__again').trigger('click')
    expect(question.find('.quiz-set-question__form').exists()).toBe(true)

    // 父页静默刷新回同一条 failed 记录：不许把表单顶掉（这是原来就有的约束）
    quizSetsApi.getQuizSet.mockResolvedValue(
      detail(attempt({ judge_status: 'failed', is_correct: null, stale: true })),
    )
    await wrapper.setProps({ id: 'set-1' })
    await flushPromises()

    expect(wrapper.findAll('.quiz-set-question')[0]!.find('.quiz-set-question__form').exists()).toBe(
      true,
    )
  })
})

describe('Q5c #19：轮询的停止条件含 stale', () => {
  it('未滞留的 pending 会轮询；一旦只剩滞留的 pending 就停', async () => {
    // 首屏：有题在判 → 轮询该起来
    quizSetsApi.getQuizSet.mockResolvedValueOnce(detail(attempt()))
    const wrapper = await mountPage()
    expect(quizSetsApi.getQuizSet).toHaveBeenCalledTimes(1)

    // 之后这一行被判定为滞留（进程被 kill 的那一轮）：界面改成「未判」+「重判」
    quizSetsApi.getQuizSet.mockResolvedValue(
      detail(attempt({ stale: true }), {
        stats: { total: 1, attempted: 0, correct: 0, accuracy: 0, judging: 0, unjudged: 1 },
      }),
    )
    await vi.advanceTimersByTimeAsync(QUIZ_SET_POLL_INTERVAL_MS)
    await flushPromises()
    expect(quizSetsApi.getQuizSet).toHaveBeenCalledTimes(2)
    expect(wrapper.get('[data-stat="unjudged"]').text()).toContain('1 题未判')
    expect(wrapper.find('[data-stat="judging"]').exists()).toBe(false)

    // 再走三轮：一次都不该再拉。不判断滞留的话，被 kill 的行会让前端每 2 秒打一次
    // 接口直到关页面
    await vi.advanceTimersByTimeAsync(QUIZ_SET_POLL_INTERVAL_MS * 3)
    await flushPromises()
    expect(quizSetsApi.getQuizSet).toHaveBeenCalledTimes(2)
  })

  it('有未滞留的 pending → 会轮询，判完之后自己停', async () => {
    quizSetsApi.getQuizSet.mockResolvedValueOnce(detail(attempt()))
    quizSetsApi.getQuizSet.mockResolvedValue(
      detail(doneAttempt(), {
        stats: { total: 1, attempted: 1, correct: 0, accuracy: 0, judging: 0, unjudged: 0 },
      }),
    )
    const wrapper = await mountPage()
    expect(wrapper.get('[data-stat="judging"]').text()).toContain('1 题判卷中')
    expect(quizSetsApi.getQuizSet).toHaveBeenCalledTimes(1)

    await vi.advanceTimersByTimeAsync(QUIZ_SET_POLL_INTERVAL_MS)
    await flushPromises()
    expect(quizSetsApi.getQuizSet).toHaveBeenCalledTimes(2)

    // 全部有结论了：定时器停掉，不再拉
    await vi.advanceTimersByTimeAsync(QUIZ_SET_POLL_INTERVAL_MS * 3)
    await flushPromises()
    expect(quizSetsApi.getQuizSet).toHaveBeenCalledTimes(2)
    expect(wrapper.find('[data-stat="judging"]').exists()).toBe(false)
  })
})

describe('Q5c #20：pending 不显示成失败', () => {
  function mountQuestion(patch: Partial<QuizSetAttempt>) {
    return mount(QuizSetQuestion, {
      props: {
        question: { ...FILL, latest_attempt: attempt(patch) },
        setId: 'set-1',
        notebookId: 'nb-1',
        quizType: 'material_quiz' as const,
        index: 1,
      },
    })
  }

  it('judge_status=pending（未滞留）→ 灰「正在判卷…」，不给重判、不给答案', () => {
    const wrapper = mountQuestion({})
    const verdict = wrapper.get('.quiz-set-question__verdict')
    expect(verdict.text()).toBe('正在判卷…')
    expect(verdict.classes()).toContain('quiz-set-question__verdict--pending')
    // 不是「判卷失败」：那是另一档，用户看到会去点一个后端会 409 的按钮
    expect(wrapper.text()).not.toContain('判卷失败')
    expect(wrapper.find('.quiz-set-question__regrade').exists()).toBe(false)
    // 还没判：参考答案一个字都不给
    expect(wrapper.get('.quiz-set-question__facts').text()).not.toContain('标准答案')
  })

  it('pending 且 stale → 「判卷可能卡住了」+「重判」（那是唯一的恢复入口）', () => {
    const wrapper = mountQuestion({ stale: true })
    expect(wrapper.get('.quiz-set-question__verdict').text()).toBe('判卷可能卡住了')
    expect(wrapper.get('.quiz-set-question__regrade').text()).toBe('重判')
  })

  it('failed → 仍是「判卷失败」+「重判」（三态各说各的）', () => {
    const wrapper = mountQuestion({ judge_status: 'failed', is_correct: null })
    expect(wrapper.get('.quiz-set-question__verdict').text()).toBe('判卷失败')
    expect(wrapper.find('.quiz-set-question__regrade').exists()).toBe(true)
  })
})

describe('Q5c #21：轮询间隔复用 QUIZ_SET_POLL_INTERVAL_MS', () => {
  it('差 1ms 不发、到点才发 —— 间隔就是那个常数，没有第二个字面量', async () => {
    quizSetsApi.getQuizSet.mockResolvedValue(detail(attempt()))
    await mountPage()
    expect(quizSetsApi.getQuizSet).toHaveBeenCalledTimes(1)

    await vi.advanceTimersByTimeAsync(QUIZ_SET_POLL_INTERVAL_MS - 1)
    await flushPromises()
    expect(quizSetsApi.getQuizSet).toHaveBeenCalledTimes(1)

    await vi.advanceTimersByTimeAsync(1)
    await flushPromises()
    expect(quizSetsApi.getQuizSet).toHaveBeenCalledTimes(2)
  })
})
