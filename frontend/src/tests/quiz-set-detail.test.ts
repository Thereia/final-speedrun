// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'

// 只替换网络函数：quizTypeOf 用真实现（详情页靠它把 source 推成 submit 的 quiz_type）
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
import { routes } from '../router'
import type {
  QuizSetAttempt,
  QuizSetDetail as QuizSetDetailData,
  QuizSetQuestion as QuizSetQuestionModel,
} from '../api/quiz-sets'

function detail(patch: Partial<QuizSetDetailData> = {}): QuizSetDetailData {
  return {
    id: 'set-1',
    notebook_id: 'nb-1',
    title: '课件自测 · 11-25 22:03',
    source: 'material',
    difficulty: 'medium',
    requested_count: 2,
    generated_count: 2,
    failed_count: 0,
    status: 'completed',
    origin: 'generated',
    error_message: null,
    auto_retries_used: 0,
    created_at: '2026-11-25T14:00:00Z',
    started_at: '2026-11-25T14:00:00Z',
    completed_at: '2026-11-25T14:03:00Z',
    quizzes: [
      {
        id: 'q-choice',
        quiz_type: 'single_choice',
        question: 'LR(1) 与 SLR(1) 的核心区别是什么？',
        difficulty: 'medium',
        options: ['向前看符集合不同', '状态数不同'],
        latest_attempt: null,
        knowledge_point_id: null,
      },
      {
        id: 'q-fill',
        quiz_type: 'fill_blank',
        question: '写出消除左递归的通用形式',
        difficulty: 'hard',
        options: null,
        latest_attempt: null,
        knowledge_point_id: null,
      },
    ],
    // 已做 1 道、那道答对：正确率就是 1.0（1/1）；没有未判的题
    stats: { total: 2, attempted: 1, correct: 1, accuracy: 1, unjudged: 0, judging: 0 },
    // 知识点是增强字段：默认这份详情没有它（老套卡），要它的用例自己传
    knowledge_points: [],
    // Q2：卡片按它查「这份资料的知识点有没有在整理」，夹具给空数组
    source_file_ids: [],
    ...patch,
  }
}

/** 详情里带回的「最新一次作答」：刷新后靠它恢复已答状态 */
function attempt(patch: Partial<QuizSetAttempt> = {}): QuizSetAttempt {
  return {
    user_answer: '向前看符集合不同',
    correct_answer: '向前看符集合不同',
    is_correct: true,
    attempt_number: 2,
    created_at: '2026-11-25T14:05:00Z',
    ...patch,
  }
}

/** 页面按 props 拿 id（路由 props: true），单测直接传 getId，不碰 route 对象 */
async function mountPage() {
  const router = createRouter({ history: createMemoryHistory(), routes })
  const wrapper = mount(QuizSetDetail, {
    props: { id: 'set-1' },
    global: { plugins: [router] },
  })
  await flushPromises()
  return wrapper
}

/** 弹层 Teleport 到 body，需要用真实 DOM 找元素 */
function el<T extends Element>(selector: string): T {
  const node = document.querySelector<T>(selector)
  if (!node) {
    throw new Error(`找不到 ${selector}`)
  }
  return node
}

beforeEach(() => {
  vi.clearAllMocks()
  quizSetsApi.getQuizSet.mockResolvedValue(detail())
  // clearAllMocks 不清返回值：重判的桩每个用例自己给，别让上一个用例的结论漏进来
  quizzesApi.regradeQuizAnswer.mockReset()
})

afterEach(() => {
  document.body.innerHTML = ''
})

describe('试题集页：标题与统计', () => {
  it('按 id 拉详情，渲染标题、统计（题数 / 已做 / 正确率）与题目列表', async () => {
    const wrapper = await mountPage()

    expect(quizSetsApi.getQuizSet).toHaveBeenCalledWith('set-1')
    expect(wrapper.get('.quiz-set-page__title').text()).toBe('课件自测 · 11-25 22:03')

    // 三个数字都来自返回的 stats，不是前端另算的
    expect(wrapper.get('[data-stat="total"]').text()).toBe('2')
    expect(wrapper.get('[data-stat="attempted"]').text()).toBe('1')
    expect(wrapper.get('[data-stat="accuracy"]').text()).toBe('100.0%')

    expect(wrapper.findAll('.quiz-set-question')).toHaveLength(2)
  })

  it('改名：确认后 PATCH，标题跟着变', async () => {
    quizSetsApi.renameQuizSet.mockResolvedValue({
      ...detail(),
      title: '期末冲刺 · 正则',
    })
    const wrapper = await mountPage()

    await wrapper.get('[data-action="rename"]').trigger('click')
    await flushPromises()

    const input = el<HTMLInputElement>('.text-input-dialog__input')
    expect(input.value).toBe('课件自测 · 11-25 22:03')
    input.value = '期末冲刺 · 正则'
    input.dispatchEvent(new Event('input'))
    await flushPromises()
    el<HTMLButtonElement>('.text-input-dialog__button--confirm').click()
    await flushPromises()

    expect(quizSetsApi.renameQuizSet).toHaveBeenCalledWith('set-1', '期末冲刺 · 正则')
    expect(wrapper.get('.quiz-set-page__title').text()).toBe('期末冲刺 · 正则')
  })

  it('加载失败时给原因，重试能拉回来', async () => {
    quizSetsApi.getQuizSet.mockRejectedValueOnce(new Error('试题集不存在'))
    const wrapper = await mountPage()

    expect(wrapper.get('.quiz-set-page__error').text()).toContain('试题集不存在')

    await wrapper.get('.quiz-set-page__link').trigger('click')
    await flushPromises()
    expect(wrapper.findAll('.quiz-set-question')).toHaveLength(2)
  })
})

describe('试题集页：逐题作答', () => {
  it('解析：作答后从提交响应带出来，作答前不渲染这一行', async () => {
    quizzesApi.submitQuizAnswer.mockResolvedValue({
      is_correct: true,
      correct_answer: '向前看符集合不同',
      user_answer: '向前看符集合不同',
      attempt_number: 1,
      quiz: {
        id: 'q-choice',
        type: 'material_quiz',
        question: 'LR(1) 与 SLR(1) 的核心区别是什么？',
        difficulty: null,
        options: ['向前看符集合不同', '状态数不同'],
        explanation: 'LR(1) 的向前看是一个终结符，SLR(1) 用 FOLLOW 集。',
      },
    })
    const wrapper = await mountPage()

    const first = wrapper.findAll('.quiz-set-question')[0]!
    // 作答前：解析会说答案，页面上一个字都不能有
    expect(first.find('.quiz-set-question__explanation').exists()).toBe(false)

    await first.findAll('.quiz-set-question__option')[0]!.trigger('click')
    await first.get('.quiz-set-question__submit').trigger('click')
    await flushPromises()

    expect(first.get('.quiz-set-question__explanation').text()).toContain(
      'LR(1) 的向前看是一个终结符',
    )
  })

  it('解析：刷新后（详情带 latest_attempt + explanation）也要显示', async () => {
    quizSetsApi.getQuizSet.mockResolvedValue(
      detail({
        quizzes: [
          {
            id: 'q-choice',
            quiz_type: 'single_choice',
            question: 'LR(1) 与 SLR(1) 的核心区别是什么？',
            difficulty: null,
            options: ['向前看符集合不同', '状态数不同'],
            explanation: 'LR(1) 的向前看是一个终结符。',
            latest_attempt: attempt(),
            knowledge_point_id: null,
          },
        ],
      }),
    )
    const wrapper = await mountPage()

    expect(wrapper.get('.quiz-set-question__explanation').text()).toContain(
      'LR(1) 的向前看是一个终结符',
    )
  })

  it('选择题：点选项 → 提交 → 显示对错 / 标准答案 / 第几次，并刷新统计', async () => {
    quizzesApi.submitQuizAnswer.mockResolvedValue({
      is_correct: true,
      correct_answer: '向前看符集合不同',
      user_answer: '向前看符集合不同',
      attempt_number: 2,
      quiz: {
        id: 'q-choice',
        type: 'material_quiz',
        question: 'LR(1) 与 SLR(1) 的核心区别是什么？',
        difficulty: 'medium',
        options: ['向前看符集合不同', '状态数不同'],
      },
    })
    const wrapper = await mountPage()

    const first = wrapper.findAll('.quiz-set-question')[0]!
    const options = first.findAll('.quiz-set-question__option')
    expect(options).toHaveLength(2)
    await options[0]!.trigger('click')
    await first.get('.quiz-set-question__submit').trigger('click')
    await flushPromises()

    const [notebookId, quizId, args] = quizzesApi.submitQuizAnswer.mock.calls[0] ?? []
    expect(notebookId).toBe('nb-1')
    expect(quizId).toBe('q-choice')
    // 合表后题目没有类型列：quiz_type 按套卡的 source 推（这里 source=material）
    expect(args.quizType).toBe('material_quiz')
    expect(args.answer).toBe('向前看符集合不同')
    expect(typeof args.timeSpentSeconds).toBe('number')

    expect(first.get('.quiz-set-question__verdict').text()).toContain('答对了')
    const facts = first.get('.quiz-set-question__facts').text()
    expect(facts).toContain('向前看符集合不同')
    expect(facts).toContain('第 2 次')

    // 答完一题要重新拉详情，统计才有机会变（第二次调用）
    expect(quizSetsApi.getQuizSet).toHaveBeenCalledTimes(2)
  })

  it('填空题：空答案不能提交，提交后显示标准答案与我的答案', async () => {
    quizzesApi.submitQuizAnswer.mockResolvedValue({
      is_correct: false,
      correct_answer: "A -> Aa | b 改写为 A -> bA'",
      user_answer: '不知道',
      attempt_number: 1,
      quiz: {
        id: 'q-fill',
        type: 'material_quiz',
        question: '写出消除左递归的通用形式',
        difficulty: 'hard',
        options: null,
      },
    })
    const wrapper = await mountPage()

    const second = wrapper.findAll('.quiz-set-question')[1]!
    const submit = second.get('.quiz-set-question__submit')
    expect(submit.attributes('disabled')).toBeDefined()

    const input = second.get<HTMLTextAreaElement>('.quiz-set-question__input')
    await input.setValue('不知道')
    await submit.trigger('click')
    await flushPromises()

    expect(second.get('.quiz-set-question__verdict').text()).toContain('答错了')
    const facts = second.get('.quiz-set-question__facts').text()
    expect(facts).toContain('不知道')
    expect(facts).toContain("A -> bA'")
  })

  it('提交失败时只在这一题里报原因，不当作答对', async () => {
    quizzesApi.submitQuizAnswer.mockRejectedValue(new Error('无权访问笔记本'))
    const wrapper = await mountPage()

    const second = wrapper.findAll('.quiz-set-question')[1]!
    await second.get<HTMLTextAreaElement>('.quiz-set-question__input').setValue('先构造 NFA')
    await second.get('.quiz-set-question__submit').trigger('click')
    await flushPromises()

    expect(second.get('.quiz-set-question__error').text()).toContain('无权访问笔记本')
    expect(second.find('.quiz-set-question__verdict').exists()).toBe(false)
  })

  it('试卷来源的套卡提交时带 past_exam_quiz', async () => {
    quizSetsApi.getQuizSet.mockResolvedValue(detail({ source: 'past_exam' }))
    quizzesApi.submitQuizAnswer.mockResolvedValue({
      is_correct: true,
      correct_answer: '向前看符集合不同',
      user_answer: '向前看符集合不同',
      attempt_number: 1,
      quiz: {
        id: 'q-choice',
        type: 'past_exam_quiz',
        question: 'LR(1) 与 SLR(1) 的核心区别是什么？',
        difficulty: 'medium',
        options: ['向前看符集合不同', '状态数不同'],
      },
    })
    const wrapper = await mountPage()

    const first = wrapper.findAll('.quiz-set-question')[0]!
    await first.findAll('.quiz-set-question__option')[0]!.trigger('click')
    await first.get('.quiz-set-question__submit').trigger('click')
    await flushPromises()

    expect(quizzesApi.submitQuizAnswer.mock.calls[0]?.[2].quizType).toBe('past_exam_quiz')
  })
})

describe('试题集页：刷新后仍是已答状态', () => {
  it('详情里带 latest_attempt 的题直接显示结果面板，不出现答题表单', async () => {
    quizSetsApi.getQuizSet.mockResolvedValue(
      detail({
        quizzes: [
          {
            id: 'q-choice',
            quiz_type: 'single_choice',
            question: 'LR(1) 与 SLR(1) 的核心区别是什么？',
            difficulty: 'medium',
            options: ['向前看符集合不同', '状态数不同'],
            latest_attempt: attempt(),
            knowledge_point_id: null,
          },
          {
            id: 'q-fill',
            quiz_type: 'fill_blank',
            question: '写出消除左递归的通用形式',
            difficulty: 'hard',
            options: null,
            latest_attempt: null,
            knowledge_point_id: null,
          },
        ],
      }),
    )
    const wrapper = await mountPage()

    const questions = wrapper.findAll('.quiz-set-question')
    const answered = questions[0]!
    const untouched = questions[1]!

    // 答过的题：没有表单，直接是上次的结果（对错 / 标准答案 / 我的答案 / 第几次）
    expect(answered.find('.quiz-set-question__form').exists()).toBe(false)
    expect(answered.get('.quiz-set-question__verdict').text()).toContain('答对了')
    const facts = answered.get('.quiz-set-question__facts').text()
    expect(facts).toContain('向前看符集合不同')
    expect(facts).toContain('第 2 次')

    // 没答过的题：照旧是表单
    expect(untouched.find('.quiz-set-question__form').exists()).toBe(true)
    expect(untouched.find('.quiz-set-question__verdict').exists()).toBe(false)
  })

  it('「再答一次」退回表单，提交后用新结果覆盖（次数继续累加）', async () => {
    quizSetsApi.getQuizSet.mockResolvedValue(
      detail({
        quizzes: [
          {
            id: 'q-choice',
            quiz_type: 'single_choice',
            question: 'LR(1) 与 SLR(1) 的核心区别是什么？',
            difficulty: 'medium',
            options: ['向前看符集合不同', '状态数不同'],
            latest_attempt: attempt(),
            knowledge_point_id: null,
          },
        ],
      }),
    )
    quizzesApi.submitQuizAnswer.mockResolvedValue({
      is_correct: false,
      correct_answer: '向前看符集合不同',
      user_answer: '状态数不同',
      attempt_number: 3,
      quiz: {
        id: 'q-choice',
        type: 'material_quiz',
        question: 'LR(1) 与 SLR(1) 的核心区别是什么？',
        difficulty: 'medium',
        options: ['向前看符集合不同', '状态数不同'],
      },
    })
    const wrapper = await mountPage()

    const first = wrapper.findAll('.quiz-set-question')[0]!
    await first.get('.quiz-set-question__again').trigger('click')

    expect(first.find('.quiz-set-question__result').exists()).toBe(false)
    expect(first.find('.quiz-set-question__form').exists()).toBe(true)
    // 表单是空的：上次选的选项不残留
    expect(first.get('.quiz-set-question__submit').attributes('disabled')).toBeDefined()

    await first.findAll('.quiz-set-question__option')[1]!.trigger('click')
    await first.get('.quiz-set-question__submit').trigger('click')
    await flushPromises()

    expect(quizzesApi.submitQuizAnswer.mock.calls[0]?.[2].answer).toBe('状态数不同')
    expect(first.get('.quiz-set-question__verdict').text()).toContain('答错了')
    expect(first.get('.quiz-set-question__facts').text()).toContain('第 3 次')
  })
})

describe('试题集页：本套覆盖的知识点', () => {
  /** 两个章节、三个知识点；题只挂了其中两个 */
  const POINTS = [
    { id: 'kp-1', file_id: 'f-parse', page: 3, chapter: '语法分析', point: 'LL(1) 判定条件' },
    { id: 'kp-2', file_id: 'f-parse', page: 7, chapter: '语法分析', point: 'LR(1) 项目集闭包' },
    { id: 'kp-3', file_id: 'f-lex', page: 12, chapter: '词法分析', point: '正规式到 NFA' },
  ]

  it('按章节分组列出短语，不显示页码', async () => {
    quizSetsApi.getQuizSet.mockResolvedValue(
      detail({
        knowledge_points: POINTS,
        quizzes: [
          {
            id: 'q-choice',
            quiz_type: 'single_choice',
            question: 'LR(1) 与 SLR(1) 的核心区别是什么？',
            difficulty: 'medium',
            options: ['向前看符集合不同', '状态数不同'],
            latest_attempt: null,
            knowledge_point_id: 'kp-1',
          },
          {
            id: 'q-fill',
            quiz_type: 'fill_blank',
            question: '写出消除左递归的通用形式',
            difficulty: 'hard',
            options: null,
            latest_attempt: null,
            knowledge_point_id: null,
          },
        ],
      }),
    )
    const wrapper = await mountPage()

    const block = wrapper.get('[data-block="knowledge-points"]')
    expect(block.get('.quiz-set-page__kps-title').text()).toBe('本套覆盖的知识点')

    // 章节各一组，短语落在自己那一组下面
    const groups = block.findAll('.quiz-set-page__kp-group')
    expect(groups).toHaveLength(2)
    expect(groups[0]?.get('.quiz-set-page__kp-chapter').text()).toBe('语法分析')
    expect(groups[0]?.findAll('.quiz-set-page__kp-point').map((node) => node.text())).toEqual([
      'LL(1) 判定条件',
      'LR(1) 项目集闭包',
    ])
    expect(groups[1]?.get('.quiz-set-page__kp-chapter').text()).toBe('词法分析')
    expect(groups[1]?.get('.quiz-set-page__kp-point').text()).toBe('正规式到 NFA')

    // 页码跟着数据来了，但界面不显示（§5：不显示页码角标）
    expect(block.text()).not.toContain('页')
  })

  it('参考题：每个知识点后面挂「真题 2024 第 3 题(2)」（S5）', async () => {
    quizSetsApi.getQuizSet.mockResolvedValue(
      detail({
        knowledge_points: [
          {
            ...POINTS[0]!,
            point_id: 'p-1',
            reference_questions: [
              { number: 3, sub_number: 2, page_from: 2, file_name: '2024期末.pdf' },
            ],
          },
          // 没考过的点：不摆一行空的「真题」
          { ...POINTS[1]!, point_id: 'p-2', reference_questions: [] },
        ],
      }),
    )
    const wrapper = await mountPage()

    const refs = wrapper.findAll('[data-block="reference-questions"]')
    expect(refs).toHaveLength(1)
    expect(refs[0]?.text()).toBe('真题 2024期末 第 3 题(2)')
    // 短语本身还在
    expect(wrapper.get('[data-block="knowledge-points"]').text()).toContain('LL(1) 判定条件')
  })

  it('有 knowledge_point_id 的题旁边显示短语，没挂的不显示', async () => {
    quizSetsApi.getQuizSet.mockResolvedValue(
      detail({
        knowledge_points: POINTS,
        quizzes: [
          {
            id: 'q-choice',
            quiz_type: 'single_choice',
            question: 'LR(1) 与 SLR(1) 的核心区别是什么？',
            difficulty: 'medium',
            options: ['向前看符集合不同', '状态数不同'],
            latest_attempt: null,
            knowledge_point_id: 'kp-2',
          },
          {
            id: 'q-fill',
            quiz_type: 'fill_blank',
            question: '写出消除左递归的通用形式',
            difficulty: 'hard',
            options: null,
            latest_attempt: null,
            knowledge_point_id: null,
          },
        ],
      }),
    )
    const wrapper = await mountPage()

    const questions = wrapper.findAll('.quiz-set-question')
    expect(questions[0]?.get('.quiz-set-question__kp').text()).toBe('LR(1) 项目集闭包')
    expect(questions[1]?.find('.quiz-set-question__kp').exists()).toBe(false)
  })

  it('没有知识点时整块不渲染（老套卡没这份数据，页面照常）', async () => {
    // 默认 fixture 就是 knowledge_points: []
    const wrapper = await mountPage()

    expect(wrapper.find('[data-block="knowledge-points"]').exists()).toBe(false)
    // 题目照旧，没有多出来的小字
    expect(wrapper.findAll('.quiz-set-question')).toHaveLength(2)
    expect(wrapper.findAll('.quiz-set-question__kp')).toHaveLength(0)
  })

  it('题目挂了一个不存在的知识点时，只是不显示小字，不影响做题', async () => {
    quizSetsApi.getQuizSet.mockResolvedValue(
      detail({
        // 知识点清单里没有 kp-ghost（知识点被删 / 老数据），题目却还指着它
        knowledge_points: [],
        quizzes: [
          {
            id: 'q-choice',
            quiz_type: 'single_choice',
            question: 'LR(1) 与 SLR(1) 的核心区别是什么？',
            difficulty: 'medium',
            options: ['向前看符集合不同', '状态数不同'],
            latest_attempt: null,
            knowledge_point_id: 'kp-ghost',
          },
        ],
      }),
    )
    const wrapper = await mountPage()

    expect(wrapper.find('[data-block="knowledge-points"]').exists()).toBe(false)
    expect(wrapper.findAll('.quiz-set-question__kp')).toHaveLength(0)
    expect(wrapper.findAll('.quiz-set-question__option')).toHaveLength(2)
  })
})

describe('试题集页：没生成完的状态', () => {
  it('running 时显示生成进度，而不是题目列表', async () => {
    quizSetsApi.getQuizSet.mockResolvedValue(
      detail({ status: 'running', generated_count: 1, quizzes: [], completed_at: null }),
    )
    const wrapper = await mountPage()

    expect(wrapper.get('.quiz-set-page__status').text()).toContain('正在生成…')
    expect(wrapper.get('.quiz-set-page__status').text()).toContain('已生成 1/2')
    expect(wrapper.findAll('.quiz-set-question')).toHaveLength(0)
  })

  it('failed 时显示原因，不给做题入口', async () => {
    quizSetsApi.getQuizSet.mockResolvedValue(
      detail({
        status: 'failed',
        generated_count: 0,
        failed_count: 2,
        quizzes: [],
        error_message: 'JSON 被 max_tokens 截断',
      }),
    )
    const wrapper = await mountPage()

    expect(wrapper.get('.quiz-set-page__status').text()).toContain('JSON 被 max_tokens 截断')
    expect(wrapper.findAll('.quiz-set-question')).toHaveLength(0)
  })
})

/**
 * Q4（`docs/spec-q4-short-answer.md` §6.1）：作答控件按 `quiz_type` 分支。
 *
 * 关键是填空与简答：两者的 `options` 都是 `null`，靠「有没有选项」永远分不出来
 * （这正是 Q4 给 quizzes 加一列 `quiz_type` 的原因）。所以这组用例同时钉住控件与
 * 题头标签，写死 `options: null`。
 */
function shortQuestion(patch: Partial<QuizSetQuestionModel> = {}): QuizSetQuestionModel {
  return {
    id: 'q-short',
    quiz_type: 'short_answer',
    question: '消除左递归的两条通用做法，各写一句。',
    difficulty: null,
    options: null,
    latest_attempt: null,
    knowledge_point_id: null,
    ...patch,
  }
}

/** 只放一道简答题的套卡：结果面板的用例都从它开始 */
function shortOnly(patch: Partial<QuizSetDetailData> = {}): QuizSetDetailData {
  return detail({
    requested_count: 1,
    generated_count: 1,
    quizzes: [shortQuestion()],
    stats: { total: 1, attempted: 0, correct: 0, accuracy: 0, unjudged: 0, judging: 0 },
    ...patch,
  })
}

describe('Q4：quiz_type 决定作答控件', () => {
  it('选择 → 选项按钮，填空 → 单行 input，简答 → 4 行 textarea + 「提交并判卷」', async () => {
    quizSetsApi.getQuizSet.mockResolvedValue(
      detail({
        requested_count: 3,
        generated_count: 3,
        quizzes: [
          {
            id: 'q-choice',
            quiz_type: 'single_choice',
            question: 'LR(1) 与 SLR(1) 的核心区别是什么？',
            difficulty: null,
            options: ['向前看符集合不同', '状态数不同'],
            latest_attempt: null,
            knowledge_point_id: null,
          },
          // 填空与简答的 options 完全一样（都是 null）：题型只能来自 quiz_type
          shortQuestion({
            id: 'q-fill',
            quiz_type: 'fill_blank',
            question: '写出消除左递归的通用形式',
          }),
          shortQuestion(),
        ],
        stats: { total: 3, attempted: 0, correct: 0, accuracy: 0, unjudged: 0, judging: 0 },
      }),
    )
    const wrapper = await mountPage()

    const [choice, fill, short] = wrapper.findAll('.quiz-set-question')

    // 选择题：选项按钮，没有输入控件
    expect(choice!.findAll('.quiz-set-question__option')).toHaveLength(2)
    expect(choice!.find('.quiz-set-question__input').exists()).toBe(false)
    expect(choice!.get('[data-quiz-type]').text()).toBe('选择题')
    expect(choice!.get('.quiz-set-question__submit').text()).toBe('提交答案')

    // 填空题：单行 input
    const fillInput = fill!.get('.quiz-set-question__input')
    expect(fillInput.element.tagName).toBe('INPUT')
    expect(fill!.get('[data-quiz-type]').text()).toBe('填空题')
    expect(fill!.findAll('.quiz-set-question__option')).toHaveLength(0)

    // 简答题：4 行 textarea，按钮文案说清「提交就会判卷」
    const shortInput = short!.get('.quiz-set-question__input')
    expect(shortInput.element.tagName).toBe('TEXTAREA')
    expect((shortInput.element as HTMLTextAreaElement).rows).toBe(4)
    expect(short!.get('[data-quiz-type]').text()).toBe('简答题')
    expect(short!.get('.quiz-set-question__submit').text()).toBe('提交并判卷')
  })

  it('后端没给 quiz_type 时退回旧推断（有选项 = 选择题），页面不白', async () => {
    quizSetsApi.getQuizSet.mockResolvedValue(
      detail({
        quizzes: [
          {
            id: 'q-choice',
            quiz_type: null,
            question: 'LR(1) 与 SLR(1) 的核心区别是什么？',
            difficulty: null,
            options: ['向前看符集合不同', '状态数不同'],
            latest_attempt: null,
            knowledge_point_id: null,
          },
          shortQuestion({ id: 'q-fill', quiz_type: null }),
        ],
        stats: { total: 2, attempted: 0, correct: 0, accuracy: 0, unjudged: 0, judging: 0 },
      }),
    )
    const wrapper = await mountPage()

    const [choice, fill] = wrapper.findAll('.quiz-set-question')
    expect(choice!.findAll('.quiz-set-question__option')).toHaveLength(2)
    expect(choice!.get('[data-quiz-type]').text()).toBe('选择题')
    expect(fill!.get('.quiz-set-question__input').element.tagName).toBe('INPUT')
  })
})

describe('Q4：判卷结果', () => {
  it('判卷失败：灰色「判卷失败」+「重判」，不冒充「答错了」', async () => {
    quizzesApi.submitQuizAnswer.mockResolvedValue({
      is_correct: null,
      judge_status: 'failed',
      judge_verdict: null,
      judge_reason: '判卷失败，可点重判',
      // 判卷失败没有结论，参考答案也不给（Q5b §1.1 最后一行）
      correct_answer: null,
      user_answer: '提取公共左因子',
      attempt_number: 1,
      quiz: {
        id: 'q-short',
        type: 'material_quiz',
        question: '消除左递归的两条通用做法，各写一句。',
        difficulty: null,
        options: null,
      },
    })
    quizSetsApi.getQuizSet.mockResolvedValue(shortOnly())
    const wrapper = await mountPage()

    const question = wrapper.findAll('.quiz-set-question')[0]!
    await question.get('.quiz-set-question__input').setValue('提取公共左因子')
    await question.get('.quiz-set-question__submit').trigger('click')
    await flushPromises()

    const verdict = question.get('.quiz-set-question__verdict')
    expect(verdict.text()).toBe('判卷失败')
    expect(verdict.classes()).toContain('quiz-set-question__verdict--pending')
    expect(question.text()).not.toContain('答对了')
    expect(question.text()).not.toContain('答错了')
    expect(question.get('.quiz-set-question__regrade').text()).toBe('重判')
    // 判卷理由照样给用户看（后端在那句话里说「可点重判」）
    expect(question.get('.quiz-set-question__reason').text()).toBe('判卷失败，可点重判')
    // 判卷失败不显示标准答案（Q5b：没判出结论就不给答案）
    expect(question.get('.quiz-set-question__facts').text()).not.toContain('标准答案')
    expect(question.get('.quiz-set-question__facts').text()).not.toContain('代入法消除间接左递归')
  })

  it('刷新后（latest_attempt 没有结论）也是「判卷失败」，不是红色的「答错了」', async () => {
    quizSetsApi.getQuizSet.mockResolvedValue(
      shortOnly({
        quizzes: [
          shortQuestion({
            latest_attempt: attempt({
              user_answer: '不知道',
              correct_answer: '提取公共左因子；代入法消除间接左递归',
              is_correct: null,
              attempt_number: 1,
            }),
          }),
        ],
        stats: { total: 1, attempted: 1, correct: 0, accuracy: 0, unjudged: 1, judging: 0 },
      }),
    )
    const wrapper = await mountPage()

    const verdict = wrapper.get('.quiz-set-question__verdict')
    expect(verdict.text()).toBe('判卷失败')
    expect(wrapper.find('.quiz-set-question__regrade').exists()).toBe(true)
  })

  it('重判成功：面板换成新结论，「重判」按钮消失，并让页面刷新统计', async () => {
    quizSetsApi.getQuizSet.mockResolvedValue(
      shortOnly({
        quizzes: [
          shortQuestion({
            latest_attempt: attempt({
              user_answer: '提取公共左因子；代入法',
              correct_answer: '提取公共左因子；代入法消除间接左递归',
              is_correct: null,
              attempt_number: 1,
            }),
          }),
        ],
        stats: { total: 1, attempted: 1, correct: 0, accuracy: 0, unjudged: 1, judging: 0 },
      }),
    )
    quizzesApi.regradeQuizAnswer.mockResolvedValue({
      is_correct: true,
      judge_status: 'done',
      judge_reason: '命中全部要点',
    })
    const wrapper = await mountPage()

    const question = wrapper.findAll('.quiz-set-question')[0]!
    expect(question.get('.quiz-set-question__verdict').text()).toBe('判卷失败')

    await question.get('.quiz-set-question__regrade').trigger('click')
    await flushPromises()

    expect(quizzesApi.regradeQuizAnswer).toHaveBeenCalledWith('set-1', 'q-short')
    expect(question.get('.quiz-set-question__verdict').text()).toBe('✓ 答对了')
    expect(question.get('.quiz-set-question__reason').text()).toBe('命中全部要点')
    expect(question.find('.quiz-set-question__regrade').exists()).toBe(false)
    // 判出结论后「未判」的题数变了：重新拉一次详情
    expect(quizSetsApi.getQuizSet).toHaveBeenCalledTimes(2)
  })

  it('重判进行中：按钮置灰显示「判卷中…」，连点也不会发第二次请求', async () => {
    quizSetsApi.getQuizSet.mockResolvedValue(
      shortOnly({
        quizzes: [shortQuestion({ latest_attempt: attempt({ is_correct: null }) })],
      }),
    )
    let finishRegrade: (value: unknown) => void = () => {}
    quizzesApi.regradeQuizAnswer.mockReturnValue(
      new Promise((resolve) => {
        finishRegrade = resolve
      }),
    )
    const wrapper = await mountPage()

    const question = wrapper.findAll('.quiz-set-question')[0]!
    const button = question.get('.quiz-set-question__regrade')
    await button.trigger('click')

    expect(button.text()).toBe('判卷中…')
    expect(button.attributes('disabled')).toBeDefined()
    await button.trigger('click')
    expect(quizzesApi.regradeQuizAnswer).toHaveBeenCalledTimes(1)

    finishRegrade({ is_correct: true, judge_status: 'done', judge_reason: null })
    await flushPromises()
    expect(question.get('.quiz-set-question__verdict').text()).toBe('✓ 答对了')
  })

  it('重判 409（已判完或正在判）：错误原样显示，面板保持「判卷失败」', async () => {
    quizSetsApi.getQuizSet.mockResolvedValue(
      shortOnly({
        quizzes: [shortQuestion({ latest_attempt: attempt({ is_correct: null }) })],
      }),
    )
    // http 层把 409 的 detail 包成 Error.message
    quizzesApi.regradeQuizAnswer.mockRejectedValue(new Error('这道题已经判完了，无需重判'))
    const wrapper = await mountPage()

    const question = wrapper.findAll('.quiz-set-question')[0]!
    await question.get('.quiz-set-question__regrade').trigger('click')
    await flushPromises()

    expect(question.get('.quiz-set-question__error').text()).toContain('这道题已经判完了')
    // 状态不变：没拿到新结论就还是未判，按钮留在原地可以再试
    expect(question.get('.quiz-set-question__verdict').text()).toBe('判卷失败')
    expect(question.find('.quiz-set-question__regrade').exists()).toBe(true)
  })

  it('部分正确：黄色「部分正确」+ judge_reason 原文照排（命中 2/3 条要点）', async () => {
    const REASON = '部分正确：命中 2/3 条要点，缺：消除间接左递归'
    quizzesApi.submitQuizAnswer.mockResolvedValue({
      is_correct: false,
      judge_status: 'done',
      judge_verdict: 'partial',
      judge_reason: REASON,
      // partial 不给参考答案（Q5b §1.1）：给了就等于把他没答到的那几条念出来
      correct_answer: null,
      user_answer: '提取公共左因子；消除直接左递归',
      attempt_number: 1,
      quiz: {
        id: 'q-short',
        type: 'material_quiz',
        question: '消除左递归的两条通用做法，各写一句。',
        difficulty: null,
        options: null,
      },
    })
    quizSetsApi.getQuizSet.mockResolvedValue(shortOnly())
    const wrapper = await mountPage()

    const question = wrapper.findAll('.quiz-set-question')[0]!
    await question.get('.quiz-set-question__input').setValue('提取公共左因子；消除直接左递归')
    await question.get('.quiz-set-question__submit').trigger('click')
    await flushPromises()

    const verdict = question.get('.quiz-set-question__verdict')
    // partial 是「小错」：黄色，不能画成红色的「答错了」
    expect(verdict.text()).toBe('◐ 部分正确')
    expect(verdict.classes()).toContain('quiz-set-question__verdict--partial')
    // 一字不改：那句话里的「命中 2/3 条要点」是用户判断判卷质量的全部依据
    expect(question.get('.quiz-set-question__reason').text()).toBe(REASON)
    // 不给参考答案：整对 dt/dd 不出现，不摆一个空白占位
    expect(question.get('.quiz-set-question__facts').text()).not.toContain('标准答案')
    // 部分正确可以重判（后端准入已放开到 failed OR partial）
    expect(question.find('.quiz-set-question__regrade').exists()).toBe(true)
  })
})

describe('Q4：套卡统计里的未判题数', () => {
  it('unjudged > 0 时在正确率旁边写「N 题未判」', async () => {
    quizSetsApi.getQuizSet.mockResolvedValue(
      detail({
        requested_count: 5,
        generated_count: 5,
        // 答了 5 题、3 题判卷失败：正确率只按已判出的 2 题算（spec-q4 §5）
        stats: { total: 5, attempted: 5, correct: 2, accuracy: 1, unjudged: 3, judging: 0 },
      }),
    )
    const wrapper = await mountPage()

    expect(wrapper.get('[data-stat="accuracy"]').text()).toBe('100.0%')
    const notice = wrapper.get('[data-stat="unjudged"]')
    expect(notice.text()).toContain('3 题未判')
    // 说清口径：这几题既不算对也不算错
    expect(notice.text()).toContain('正确率只按已判出的题算')
  })

  it('unjudged = 0 时一个字都不出现', async () => {
    const wrapper = await mountPage()

    expect(wrapper.get('[data-stat="accuracy"]').text()).toBe('100.0%')
    expect(wrapper.find('[data-stat="unjudged"]').exists()).toBe(false)
  })
})

describe('Q5b：判完才给什么', () => {
  /** 一道填空题的套卡（可带已有的最新一次作答） */
  function fillOnly(patch: Partial<QuizSetQuestionModel> = {}): QuizSetDetailData {
    return detail({
      requested_count: 1,
      generated_count: 1,
      quizzes: [
        shortQuestion({
          id: 'q-fill',
          quiz_type: 'fill_blank',
          question: '进程调度里让平均等待时间最小的算法是？',
          options: null,
          ...patch,
        }),
      ],
      stats: { total: 1, attempted: patch.latest_attempt ? 1 : 0, correct: 0, accuracy: 0, unjudged: 0, judging: 0 },
    })
  }

  /** 一道选择题的套卡（答过之后才回解析） */
  function choiceOnly(patch: Partial<QuizSetQuestionModel> = {}): QuizSetDetailData {
    return detail({
      requested_count: 1,
      generated_count: 1,
      quizzes: [
        {
          id: 'q-choice',
          quiz_type: 'single_choice',
          question: '命中率是多少？',
          difficulty: null,
          options: ['A. 10%', 'B. 20%'],
          latest_attempt: null,
          knowledge_point_id: null,
          ...patch,
        },
      ],
      stats: { total: 1, attempted: patch.latest_attempt ? 1 : 0, correct: 1, accuracy: 1, unjudged: 0, judging: 0 },
    })
  }

  it('填空判对：只给评价，不给标准答案、不给解析', async () => {
    quizzesApi.submitQuizAnswer.mockResolvedValue({
      is_correct: true,
      judge_status: 'done',
      judge_verdict: 'correct',
      judge_reason: '答到了',
      correct_answer: null,
      user_answer: '短作业优先',
      attempt_number: 1,
      quiz: {
        id: 'q-fill',
        type: 'material_quiz',
        question: '进程调度里让平均等待时间最小的算法是？',
        difficulty: null,
        options: null,
        explanation: null,
      },
    })
    quizSetsApi.getQuizSet.mockResolvedValue(fillOnly())
    const wrapper = await mountPage()

    const question = wrapper.findAll('.quiz-set-question')[0]!
    await question.get('.quiz-set-question__input').setValue('短作业优先')
    await question.get('.quiz-set-question__submit').trigger('click')
    await flushPromises()

    expect(question.get('.quiz-set-question__verdict').text()).toBe('✓ 答对了')
    expect(question.get('.quiz-set-question__reason').text()).toBe('答到了')
    const facts = question.get('.quiz-set-question__facts').text()
    // 判对不给参考答案：那一对 dt/dd 整行不出现
    expect(facts).not.toContain('标准答案')
    // 解析只给选择题：填空的 explanation 是出题时的评分要点
    expect(facts).not.toContain('解析')
    // 你的答案与作答次数照旧
    expect(facts).toContain('短作业优先')
    expect(facts).toContain('第 1 次')
  })

  it('填空判错：给标准答案，仍然不给解析', async () => {
    quizzesApi.submitQuizAnswer.mockResolvedValue({
      is_correct: false,
      judge_status: 'done',
      judge_verdict: 'incorrect',
      judge_reason: '答的是响应时间，那是另一个概念',
      correct_answer: '周转时间',
      user_answer: '响应时间',
      attempt_number: 1,
      quiz: {
        id: 'q-fill',
        type: 'material_quiz',
        question: '从提交到完成所用的时间叫什么？',
        difficulty: null,
        options: null,
        explanation: null,
      },
    })
    quizSetsApi.getQuizSet.mockResolvedValue(fillOnly())
    const wrapper = await mountPage()

    const question = wrapper.findAll('.quiz-set-question')[0]!
    await question.get('.quiz-set-question__input').setValue('响应时间')
    await question.get('.quiz-set-question__submit').trigger('click')
    await flushPromises()

    expect(question.get('.quiz-set-question__verdict').text()).toBe('✗ 答错了')
    const facts = question.get('.quiz-set-question__facts').text()
    expect(facts).toContain('标准答案')
    expect(facts).toContain('周转时间')
    expect(facts).not.toContain('解析')
    // 判错不给重判：答案该给的已经给了，后端也会 409
    expect(question.find('.quiz-set-question__regrade').exists()).toBe(false)
  })

  it('选择题：标准答案与解析都给，且提交时带选项下标', async () => {
    quizzesApi.submitQuizAnswer.mockResolvedValue({
      is_correct: true,
      judge_status: 'done',
      judge_verdict: 'correct',
      judge_reason: null,
      correct_answer: '20%',
      user_answer: 'B. 20%',
      attempt_number: 1,
      quiz: {
        id: 'q-choice',
        type: 'material_quiz',
        question: '命中率是多少？',
        difficulty: null,
        options: ['A. 10%', 'B. 20%'],
        explanation: '10/50 = 20%。',
      },
    })
    quizSetsApi.getQuizSet.mockResolvedValue(choiceOnly())
    const wrapper = await mountPage()

    const question = wrapper.findAll('.quiz-set-question')[0]!
    await question.findAll('.quiz-set-question__option')[1]!.trigger('click')
    await question.get('.quiz-set-question__submit').trigger('click')
    await flushPromises()

    // 选择题按**下标**提交（后端取 options[index] 判），同时仍带选项原文
    expect(quizzesApi.submitQuizAnswer).toHaveBeenCalledWith(
      'nb-1',
      'q-choice',
      expect.objectContaining({ optionIndex: 1, answer: 'B. 20%' }),
    )
    const facts = question.get('.quiz-set-question__facts').text()
    expect(facts).toContain('标准答案')
    expect(facts).toContain('20%')
    expect(facts).toContain('解析')
    expect(facts).toContain('10/50 = 20%')
  })

  it('刷新后（latest_attempt 带判卷三档）：判对的填空仍然不给答案，但评价在', async () => {
    quizSetsApi.getQuizSet.mockResolvedValue(
      fillOnly({
        latest_attempt: attempt({
          user_answer: '短作业优先',
          correct_answer: null,
          is_correct: true,
          judge_status: 'done',
          judge_verdict: 'correct',
          judge_reason: '答到了',
          attempt_number: 1,
        }),
      }),
    )
    const wrapper = await mountPage()

    const question = wrapper.findAll('.quiz-set-question')[0]!
    expect(question.get('.quiz-set-question__verdict').text()).toBe('✓ 答对了')
    // 刷新前有评价、刷新后也有（后端 SELECT 之前没取 judge_reason）
    expect(question.get('.quiz-set-question__reason').text()).toBe('答到了')
    expect(question.get('.quiz-set-question__facts').text()).not.toContain('标准答案')
  })

  it('刷新后 partial：黄色「部分正确」，不给答案', async () => {
    quizSetsApi.getQuizSet.mockResolvedValue(
      fillOnly({
        latest_attempt: attempt({
          user_answer: '只答了结论',
          correct_answer: null,
          is_correct: false,
          judge_status: 'done',
          judge_verdict: 'partial',
          judge_reason: '部分正确：命中 1/3 条要点，缺：FIRST 集有交集',
          attempt_number: 1,
        }),
      }),
    )
    const wrapper = await mountPage()

    const question = wrapper.findAll('.quiz-set-question')[0]!
    expect(question.get('.quiz-set-question__verdict').text()).toBe('◐ 部分正确')
    expect(question.get('.quiz-set-question__reason').text()).toContain('缺：FIRST 集有交集')
    expect(question.get('.quiz-set-question__facts').text()).not.toContain('标准答案')
  })

  it('重判成判错：响应里的标准答案要渲染出来', async () => {
    quizSetsApi.getQuizSet.mockResolvedValue(
      fillOnly({
        latest_attempt: attempt({
          user_answer: '响应时间',
          correct_answer: null,
          is_correct: null,
          judge_status: 'failed',
          judge_verdict: null,
          judge_reason: '判卷失败，可点重判',
          attempt_number: 1,
        }),
      }),
    )
    quizzesApi.regradeQuizAnswer.mockResolvedValue({
      is_correct: false,
      judge_status: 'done',
      judge_verdict: 'incorrect',
      judge_reason: '答的是响应时间',
      correct_answer: '周转时间',
    })
    const wrapper = await mountPage()

    const question = wrapper.findAll('.quiz-set-question')[0]!
    expect(question.get('.quiz-set-question__facts').text()).not.toContain('标准答案')

    await question.get('.quiz-set-question__regrade').trigger('click')
    await flushPromises()

    expect(question.get('.quiz-set-question__verdict').text()).toBe('✗ 答错了')
    const facts = question.get('.quiz-set-question__facts').text()
    expect(facts).toContain('标准答案')
    expect(facts).toContain('周转时间')
    expect(question.find('.quiz-set-question__regrade').exists()).toBe(false)
  })

  it('按钮文案：填空与简答都写「提交并判卷」，选择题写「提交答案」', async () => {
    quizSetsApi.getQuizSet.mockResolvedValue(
      detail({
        requested_count: 3,
        generated_count: 3,
        quizzes: [
          {
            id: 'q-choice',
            quiz_type: 'single_choice',
            question: '命中率是多少？',
            difficulty: null,
            options: ['A. 10%', 'B. 20%'],
            latest_attempt: null,
            knowledge_point_id: null,
          },
          shortQuestion({ id: 'q-fill', quiz_type: 'fill_blank', options: null }),
          shortQuestion(),
        ],
        stats: { total: 3, attempted: 0, correct: 0, accuracy: 0, unjudged: 0, judging: 0 },
      }),
    )
    const wrapper = await mountPage()

    const [choice, fill, short] = wrapper.findAll('.quiz-set-question')
    expect(choice!.get('.quiz-set-question__submit').text()).toBe('提交答案')
    // 填空也过模型判卷了（Q4 的后补），文案不能再叫「提交答案」
    expect(fill!.get('.quiz-set-question__submit').text()).toBe('提交并判卷')
    expect(short!.get('.quiz-set-question__submit').text()).toBe('提交并判卷')
  })
})
