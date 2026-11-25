// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'

const quizzesApi = vi.hoisted(() => ({
  listQuizzes: vi.fn(),
  createGenerationJob: vi.fn(),
  getGenerationJob: vi.fn(),
  submitQuizAnswer: vi.fn(),
}))

vi.mock('../api/quizzes', () => quizzesApi)

import ArtifactRail from '../components/ArtifactRail/index.vue'
import { useNotebooksStore } from '../stores/notebooks'
import type { QuizItem } from '../api/quizzes'

const EMPTY_PAGE = { quizzes: [], pagination: { total: 0, limit: 50, offset: 0 } }

function quiz(patch: Partial<QuizItem> = {}): QuizItem {
  return {
    id: 'q-1',
    question: '正则表达式与 DFA 的等价转换有哪几步？',
    difficulty: 'easy',
    quiz_type: 'material_quiz',
    options: null,
    ...patch,
  }
}

function page(items: QuizItem[]) {
  return { quizzes: items, pagination: { total: items.length, limit: 50, offset: 0 } }
}

/** 装左栏产物区；笔记本 id 走 localStorage（store 初始化时读它），与真实刷新路径一致 */
function mountRail(notebookId: string | null = 'nb-1') {
  if (notebookId) {
    localStorage.setItem('notebook_active_id', notebookId)
  } else {
    localStorage.removeItem('notebook_active_id')
  }
  const pinia = createPinia()
  setActivePinia(pinia)
  return mount(ArtifactRail, { global: { plugins: [pinia] } })
}

/** 弹层 Teleport 到 body，用真实 DOM 点击（v-model / click 都走原生事件） */
function el<T extends Element>(selector: string): T {
  const node = document.querySelector<T>(selector)
  if (!node) {
    throw new Error(`找不到 ${selector}`)
  }
  return node
}

function optionButton(group: string, label: string): HTMLButtonElement {
  const found = Array.from(document.querySelectorAll<HTMLButtonElement>(`.${group}`)).find(
    (node) => node.textContent?.trim() === label,
  )
  if (!found) {
    throw new Error(`找不到选项「${label}」`)
  }
  return found
}

beforeEach(() => {
  localStorage.clear()
  vi.clearAllMocks()
  quizzesApi.listQuizzes.mockResolvedValue(EMPTY_PAGE)
  // 只伪造 setInterval：轮询由测试推进时钟，flushPromises 仍用真 setTimeout
  vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
})

afterEach(() => {
  vi.useRealTimers()
  document.body.innerHTML = ''
})

describe('产物区：题目列表', () => {
  it('按当前笔记本拉题，渲染题干摘要、类型与难度，并保留视频占位', async () => {
    quizzesApi.listQuizzes.mockResolvedValue(
      page([
        quiz({
          id: 'q-choice',
          question: 'LR(1) 与 SLR(1) 的核心区别是什么？',
          difficulty: 'medium',
          quiz_type: 'past_exam_quiz',
          options: ['向前看符集合不同', '状态数不同'],
        }),
        quiz({ id: 'q-fill', question: '写出消除左递归的通用形式' }),
      ]),
    )

    const wrapper = mountRail()
    await flushPromises()

    expect(quizzesApi.listQuizzes).toHaveBeenCalledWith({ notebookId: 'nb-1', limit: 50, offset: 0 })

    const items = wrapper.findAll('button.artifact-rail__item')
    expect(items).toHaveLength(2)
    expect(items[0]?.get('.artifact-rail__name-text').text()).toContain('LR(1) 与 SLR(1)')
    expect(items[0]?.text()).toContain('试卷题')
    expect(items[0]?.text()).toContain('中等')
    expect(items[0]?.text()).toContain('选择题')
    expect(items[1]?.text()).toContain('填空题')

    // 视频功能没做：占位行还在，且明确不可点
    const locked = wrapper.get('.artifact-rail__item--locked')
    expect(locked.attributes('aria-disabled')).toBe('true')
    expect(locked.text()).toContain('占位')
    expect(locked.element.tagName).not.toBe('BUTTON')
  })

  it('题干过长时截断，不把整段塞进左栏', async () => {
    const long = '这是一道很长的题目'.repeat(10)
    quizzesApi.listQuizzes.mockResolvedValue(page([quiz({ question: long })]))

    const wrapper = mountRail()
    await flushPromises()

    const text = wrapper.get('.artifact-rail__name-text').text()
    expect(text.length).toBeLessThan(long.length)
    expect(text.endsWith('…')).toBe(true)
  })

  it('没有题时给空态文案与「生成题目」按钮', async () => {
    const wrapper = mountRail()
    await flushPromises()

    expect(wrapper.get('.artifact-rail__empty').text()).toContain('还没有题目')
    const buttons = wrapper.findAll('.artifact-rail__generate')
    expect(buttons.length).toBeGreaterThan(1)
    expect(buttons.every((button) => button.attributes('disabled') === undefined)).toBe(true)
  })

  it('加载中与加载失败都有可见状态，失败能重试', async () => {
    let reject: (error: Error) => void = () => {}
    quizzesApi.listQuizzes.mockReturnValueOnce(
      new Promise((_resolve, rej) => {
        reject = rej
      }),
    )
    const wrapper = mountRail()
    await flushPromises()
    expect(wrapper.text()).toContain('题目加载中')

    reject(new Error('网络异常'))
    await flushPromises()

    expect(wrapper.get('.artifact-rail__error').text()).toContain('网络异常')
    quizzesApi.listQuizzes.mockResolvedValue(page([quiz()]))
    await wrapper.get('.artifact-rail__link').trigger('click')
    await flushPromises()
    expect(wrapper.findAll('button.artifact-rail__item')).toHaveLength(1)
  })

  it('没有当前笔记本时不发请求，只提示先选笔记本', async () => {
    const wrapper = mountRail(null)
    await flushPromises()

    expect(quizzesApi.listQuizzes).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('先选一个笔记本')
    expect(wrapper.get('.artifact-rail__head .artifact-rail__generate').attributes('disabled')).toBeDefined()
  })
})

describe('产物区：生成题目', () => {
  async function openForm(wrapper: ReturnType<typeof mountRail>) {
    await wrapper.get('.artifact-rail__head .artifact-rail__generate').trigger('click')
    await flushPromises()
  }

  it('表单默认值 → 建任务 → 轮询显示进度 → 完成后刷新列表', async () => {
    quizzesApi.listQuizzes.mockResolvedValueOnce(EMPTY_PAGE).mockResolvedValue(page([quiz({ id: 'q-new' })]))
    quizzesApi.createGenerationJob.mockResolvedValue({
      job_id: 'job-1',
      status: 'pending',
      created_at: '2026-11-25T10:00:00Z',
    })
    quizzesApi.getGenerationJob
      .mockResolvedValueOnce({
        job_id: 'job-1',
        status: 'in_progress',
        progress: { total: 3, completed: 1, failed: 0 },
        quizzes: [],
        created_at: '2026-11-25T10:00:00Z',
        completed_at: null,
      })
      .mockResolvedValueOnce({
        job_id: 'job-1',
        status: 'completed',
        progress: { total: 3, completed: 3, failed: 0 },
        quizzes: [quiz({ id: 'q-new' })],
        created_at: '2026-11-25T10:00:00Z',
        completed_at: '2026-11-25T10:01:00Z',
      })

    const wrapper = mountRail()
    await flushPromises()
    await openForm(wrapper)

    const count = el<HTMLInputElement>('.quiz-generate__count')
    count.value = '3'
    count.dispatchEvent(new Event('input'))
    await flushPromises()
    optionButton('quiz-generate__difficulty', '困难').click()
    optionButton('quiz-generate__type', '试卷题').click()
    await flushPromises()
    el<HTMLButtonElement>('.quiz-generate__confirm').click()
    await flushPromises()

    expect(quizzesApi.createGenerationJob).toHaveBeenCalledWith('nb-1', {
      count: 3,
      difficulty: 'hard',
      quiz_type: 'past_exam_quiz',
    })
    // 表单提交后关掉，进度块接手
    expect(document.querySelector('.quiz-generate')).toBeNull()
    expect(wrapper.get('.artifact-rail__job-line').text()).toContain('排队中')
    expect(wrapper.get('.artifact-rail__job-line').text()).toContain('0/3')

    vi.advanceTimersByTime(2000)
    await flushPromises()
    expect(quizzesApi.getGenerationJob).toHaveBeenCalledWith('nb-1', 'job-1')
    expect(wrapper.get('.artifact-rail__job-line').text()).toContain('1/3')

    vi.advanceTimersByTime(2000)
    await flushPromises()
    expect(wrapper.get('.artifact-rail__job-line').text()).toContain('生成完成')
    expect(wrapper.get('.artifact-rail__job-line').text()).toContain('3/3')
    // 完成后自动刷新列表：新题出现在产物区
    expect(quizzesApi.listQuizzes).toHaveBeenCalledTimes(2)
    expect(wrapper.findAll('button.artifact-rail__item')).toHaveLength(1)

    // 任务已结束：再走时钟不会继续打接口
    vi.advanceTimersByTime(6000)
    await flushPromises()
    expect(quizzesApi.getGenerationJob).toHaveBeenCalledTimes(2)
  })

  it('status=failed 时显示失败提示，并停止轮询', async () => {
    quizzesApi.createGenerationJob.mockResolvedValue({
      job_id: 'job-2',
      status: 'pending',
      created_at: '2026-11-25T10:00:00Z',
    })
    quizzesApi.getGenerationJob.mockResolvedValue({
      job_id: 'job-2',
      status: 'failed',
      progress: { total: 2, completed: 1, failed: 1 },
      quizzes: [],
      created_at: '2026-11-25T10:00:00Z',
      completed_at: '2026-11-25T10:00:30Z',
    })

    const wrapper = mountRail()
    await flushPromises()
    await openForm(wrapper)
    el<HTMLButtonElement>('.quiz-generate__confirm').click()
    await flushPromises()

    vi.advanceTimersByTime(2000)
    await flushPromises()

    expect(wrapper.get('.artifact-rail__job-line').text()).toContain('生成失败')
    expect(wrapper.get('.artifact-rail__error').text()).toContain('成功 1 / 共 2')

    vi.advanceTimersByTime(6000)
    await flushPromises()
    expect(quizzesApi.getGenerationJob).toHaveBeenCalledTimes(1)
  })

  it('轮询接口报错时把原因显示出来，不留静默失败', async () => {
    quizzesApi.createGenerationJob.mockResolvedValue({
      job_id: 'job-3',
      status: 'pending',
      created_at: '2026-11-25T10:00:00Z',
    })
    quizzesApi.getGenerationJob.mockRejectedValue(new Error('查询任务进度失败'))

    const wrapper = mountRail()
    await flushPromises()
    await openForm(wrapper)
    el<HTMLButtonElement>('.quiz-generate__confirm').click()
    await flushPromises()

    vi.advanceTimersByTime(2000)
    await flushPromises()

    expect(wrapper.get('.artifact-rail__error').text()).toContain('查询任务进度失败')
  })

  it('建任务失败时不进入轮询，只显示原因', async () => {
    quizzesApi.createGenerationJob.mockRejectedValue(new Error('笔记本上没有可用资料'))

    const wrapper = mountRail()
    await flushPromises()
    await openForm(wrapper)
    el<HTMLButtonElement>('.quiz-generate__confirm').click()
    await flushPromises()

    expect(wrapper.get('.artifact-rail__error').text()).toContain('笔记本上没有可用资料')
    vi.advanceTimersByTime(6000)
    await flushPromises()
    expect(quizzesApi.getGenerationJob).not.toHaveBeenCalled()
  })

  it('切笔记本时停掉上一本的轮询，并改拉新本的题', async () => {
    quizzesApi.createGenerationJob.mockResolvedValue({
      job_id: 'job-4',
      status: 'pending',
      created_at: '2026-11-25T10:00:00Z',
    })
    quizzesApi.getGenerationJob.mockResolvedValue({
      job_id: 'job-4',
      status: 'in_progress',
      progress: { total: 5, completed: 2, failed: 0 },
      quizzes: [],
      created_at: '2026-11-25T10:00:00Z',
      completed_at: null,
    })

    const wrapper = mountRail()
    await flushPromises()
    await openForm(wrapper)
    el<HTMLButtonElement>('.quiz-generate__confirm').click()
    await flushPromises()

    vi.advanceTimersByTime(2000)
    await flushPromises()
    expect(quizzesApi.getGenerationJob).toHaveBeenCalledTimes(1)

    useNotebooksStore().currentNotebookId = 'nb-2'
    await flushPromises()

    // 上一本的进度块不该继续挂在新笔记本名下
    expect(wrapper.find('.artifact-rail__job').exists()).toBe(false)
    expect(quizzesApi.listQuizzes).toHaveBeenLastCalledWith({ notebookId: 'nb-2', limit: 50, offset: 0 })

    vi.advanceTimersByTime(6000)
    await flushPromises()
    expect(quizzesApi.getGenerationJob).toHaveBeenCalledTimes(1)
  })

  it('组件卸载后停止轮询', async () => {
    quizzesApi.createGenerationJob.mockResolvedValue({
      job_id: 'job-5',
      status: 'pending',
      created_at: '2026-11-25T10:00:00Z',
    })
    quizzesApi.getGenerationJob.mockResolvedValue({
      job_id: 'job-5',
      status: 'in_progress',
      progress: { total: 5, completed: 1, failed: 0 },
      quizzes: [],
      created_at: '2026-11-25T10:00:00Z',
      completed_at: null,
    })

    const wrapper = mountRail()
    await flushPromises()
    await openForm(wrapper)
    el<HTMLButtonElement>('.quiz-generate__confirm').click()
    await flushPromises()

    wrapper.unmount()
    vi.advanceTimersByTime(10000)
    await flushPromises()
    expect(quizzesApi.getGenerationJob).not.toHaveBeenCalled()
  })
})

describe('产物区：做题', () => {
  it('选择题：点选项提交后显示对错、标准答案、我的答案与第几次', async () => {
    quizzesApi.listQuizzes.mockResolvedValue(
      page([
        quiz({
          id: 'q-choice',
          question: '正则表达式与 DFA 的等价转换有哪几步？',
          options: ['先构造 NFA，再子集构造', '先最小化 DFA'],
        }),
      ]),
    )
    quizzesApi.submitQuizAnswer.mockResolvedValue({
      is_correct: true,
      correct_answer: '先构造 NFA，再子集构造',
      user_answer: '先构造 NFA，再子集构造',
      attempt_number: 2,
      quiz: {
        id: 'q-choice',
        type: 'material_quiz',
        question: '正则表达式与 DFA 的等价转换有哪几步？',
        difficulty: 'easy',
        options: ['先构造 NFA，再子集构造', '先最小化 DFA'],
      },
    })

    const wrapper = mountRail()
    await flushPromises()
    await wrapper.get('button.artifact-rail__item').trigger('click')
    await flushPromises()

    const options = Array.from(document.querySelectorAll<HTMLButtonElement>('.quiz-answer__option'))
    expect(options).toHaveLength(2)
    options[0]?.click()
    await flushPromises()
    el<HTMLButtonElement>('.quiz-answer__submit').click()
    await flushPromises()

    expect(quizzesApi.submitQuizAnswer).toHaveBeenCalledTimes(1)
    const [notebookId, quizId, args] = quizzesApi.submitQuizAnswer.mock.calls[0] ?? []
    expect(notebookId).toBe('nb-1')
    expect(quizId).toBe('q-choice')
    expect(args.quizType).toBe('material_quiz')
    expect(args.answer).toBe('先构造 NFA，再子集构造')
    expect(typeof args.timeSpentSeconds).toBe('number')

    expect(el<HTMLElement>('.quiz-answer__verdict').textContent).toContain('答对了')
    expect(wrapper.text()).not.toContain('答对了') // 结果只出现在弹层里
    expect(el<HTMLElement>('.quiz-answer__correct').textContent).toContain('先构造 NFA')
    expect(el<HTMLElement>('.quiz-answer__facts').textContent).toContain('第 2 次')
  })

  it('填空题：给输入框，答错时显示标准答案与我的答案', async () => {
    quizzesApi.listQuizzes.mockResolvedValue(page([quiz({ id: 'q-fill', options: null })]))
    quizzesApi.submitQuizAnswer.mockResolvedValue({
      is_correct: false,
      correct_answer: "A -> Aa | b 改写为 A -> bA'",
      user_answer: '不知道',
      attempt_number: 1,
      quiz: {
        id: 'q-fill',
        type: 'material_quiz',
        question: '正则表达式与 DFA 的等价转换有哪几步？',
        difficulty: 'easy',
        options: null,
      },
    })

    const wrapper = mountRail()
    await flushPromises()
    await wrapper.get('button.artifact-rail__item').trigger('click')
    await flushPromises()

    const submit = el<HTMLButtonElement>('.quiz-answer__submit')
    expect(submit.disabled).toBe(true) // 空答案不能提交

    const input = el<HTMLTextAreaElement>('.quiz-answer__input')
    input.value = '不知道'
    input.dispatchEvent(new Event('input'))
    await flushPromises()
    expect(submit.disabled).toBe(false)

    submit.click()
    await flushPromises()

    expect(el<HTMLElement>('.quiz-answer__verdict').textContent).toContain('答错了')
    expect(el<HTMLElement>('.quiz-answer__facts').textContent).toContain('不知道')
    expect(el<HTMLElement>('.quiz-answer__facts').textContent).toContain("A -> bA'")
  })

  it('提交失败时在弹层里给原因，不当作答对', async () => {
    quizzesApi.listQuizzes.mockResolvedValue(page([quiz()]))
    quizzesApi.submitQuizAnswer.mockRejectedValue(new Error('无权访问笔记本'))

    const wrapper = mountRail()
    await flushPromises()
    await wrapper.get('button.artifact-rail__item').trigger('click')
    await flushPromises()

    const input = el<HTMLTextAreaElement>('.quiz-answer__input')
    input.value = '先构造 NFA'
    input.dispatchEvent(new Event('input'))
    await flushPromises()
    el<HTMLButtonElement>('.quiz-answer__submit').click()
    await flushPromises()

    expect(el<HTMLElement>('.quiz-answer__error').textContent).toContain('无权访问笔记本')
    expect(document.querySelector('.quiz-answer__verdict')).toBeNull()
  })
})
