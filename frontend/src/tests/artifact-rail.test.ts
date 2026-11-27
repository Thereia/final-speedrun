// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { flushPromises, mount } from '@vue/test-utils'

// 只替换网络函数，quizTypeOf 之类保持真实现（详情页要用它推 quiz_type）
const quizSetsApi = vi.hoisted(() => ({
  listQuizSets: vi.fn(),
  createQuizSet: vi.fn(),
  getQuizSet: vi.fn(),
  renameQuizSet: vi.fn(),
  fillQuizSetFailures: vi.fn(),
  duplicateQuizSet: vi.fn(),
  deleteQuizSet: vi.fn(),
}))

vi.mock('../api/quiz-sets', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/quiz-sets')>()),
  ...quizSetsApi,
}))

import ArtifactRail from '../components/ArtifactRail/index.vue'
import { routes } from '../router'
import { useNotebooksStore } from '../stores/notebooks'
import type { QuizSet } from '../api/quiz-sets'

function set(patch: Partial<QuizSet> = {}): QuizSet {
  return {
    id: 'set-1',
    notebook_id: 'nb-1',
    title: '课件自测 · 11-25 22:03',
    source: 'material',
    difficulty: 'medium',
    requested_count: 3,
    generated_count: 3,
    failed_count: 0,
    status: 'completed',
    origin: 'generated',
    error_message: null,
    auto_retries_used: 0,
    created_at: '2026-11-25T14:00:00Z',
    started_at: '2026-11-25T14:00:00Z',
    completed_at: '2026-11-25T14:03:00Z',
    // Q2：卡片按它查「这份资料的知识点有没有在整理」，夹具给空数组
    source_file_ids: [],
    ...patch,
  }
}

/**
 * 装左栏产物区；笔记本 id 走 localStorage（store 初始化时读它），与真实刷新路径一致。
 * 装上真路由表，是为了断言「打开」真的跳到 /quiz-sets/:id，而不是只看有没有报错。
 */
function mountRail(notebookId: string | null = 'nb-1') {
  if (notebookId) {
    localStorage.setItem('notebook_active_id', notebookId)
  } else {
    localStorage.removeItem('notebook_active_id')
  }
  const pinia = createPinia()
  setActivePinia(pinia)
  const router = createRouter({ history: createMemoryHistory(), routes })
  const wrapper = mount(ArtifactRail, { global: { plugins: [pinia, router] } })
  return { wrapper, router }
}

/** 弹层 Teleport 到 body，用真实 DOM 找元素（v-model / click 都走原生事件） */
function el<T extends Element>(selector: string): T {
  const node = document.querySelector<T>(selector)
  if (!node) {
    throw new Error(`找不到 ${selector}`)
  }
  return node
}

function card(wrapper: ReturnType<typeof mountRail>['wrapper'], kind: string) {
  return wrapper.get(`.artifact-rail__card--${kind}`)
}

/** 点某张卡上的某个动作按钮；卡片在 wrapper 里（不在 document 下），只能按组件查询 */
async function clickAct(
  wrapper: ReturnType<typeof mountRail>['wrapper'],
  kind: string,
  action: string,
): Promise<void> {
  await wrapper.get(`.artifact-rail__card--${kind} [data-action="${action}"]`).trigger('click')
  await flushPromises()
}

beforeEach(() => {
  localStorage.clear()
  vi.clearAllMocks()
  quizSetsApi.listQuizSets.mockResolvedValue([])
  // 只伪造 setInterval：轮询由测试推进时钟，flushPromises 仍用真 setTimeout
  vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
})

afterEach(() => {
  vi.useRealTimers()
  document.body.innerHTML = ''
})

describe('产物区：四类套卡', () => {
  it('灰卡（pending / running）显示占位标题与已生成 x/y，且不给任何操作', async () => {
    quizSetsApi.listQuizSets.mockResolvedValue([
      set({ id: 'set-pending', status: 'pending', generated_count: 0, completed_at: null }),
      set({ id: 'set-running', status: 'running', generated_count: 1, completed_at: null }),
    ])

    const { wrapper } = mountRail()
    await flushPromises()

    expect(quizSetsApi.listQuizSets).toHaveBeenCalledWith('nb-1')
    const cards = wrapper.findAll('.artifact-rail__card--generating')
    expect(cards).toHaveLength(2)
    expect(cards[0]?.get('.artifact-rail__name-text').text()).toBe('正在生成…')
    expect(cards[0]?.text()).toContain('已生成 0/3')
    expect(cards[1]?.text()).toContain('已生成 1/3')
    // 生成中不阻塞用户做别的事（§3）：没有动作按钮，主行也点不动
    expect(wrapper.findAll('.artifact-rail__act')).toHaveLength(0)
    expect(cards[0]?.get('button.artifact-rail__item').attributes('disabled')).toBeDefined()
  })

  it('正常卡（completed）给「标题 · N 题 · 难度 · 时间」与 改名 / 重练 / 删除', async () => {
    quizSetsApi.listQuizSets.mockResolvedValue([set()])

    const { wrapper } = mountRail()
    await flushPromises()

    const completed = card(wrapper, 'completed')
    expect(completed.get('.artifact-rail__name-text').text()).toBe('课件自测 · 11-25 22:03')
    const meta = completed.get('.artifact-rail__meta').text().replace(/\s+/g, ' ')
    expect(meta).toContain('3 题')
    expect(meta).toContain('中等')
    // 时间按本地时区格式化成 MM-DD HH:mm，不是原样贴 ISO
    expect(meta).toMatch(/\d{2}-\d{2} \d{2}:\d{2}/)

    const actions = wrapper.findAll('.artifact-rail__act').map((node) => node.attributes('data-action'))
    expect(actions).toEqual(['rename', 'duplicate', 'remove'])
  })

  it('部分失败卡 = 正常卡 + 「y 道失败」+ 补全', async () => {
    quizSetsApi.listQuizSets.mockResolvedValue([
      set({ status: 'partial', generated_count: 2, failed_count: 1, error_message: 'LLM 超时' }),
    ])

    const { wrapper } = mountRail()
    await flushPromises()

    const partial = card(wrapper, 'partial')
    expect(partial.get('.artifact-rail__meta').text()).toContain('2 题')
    expect(partial.get('.artifact-rail__failed-count').text()).toBe('1 道失败')
    // 正常卡该有的动作都在，外加「补全」
    const actions = wrapper.findAll('.artifact-rail__act').map((node) => node.attributes('data-action'))
    expect(actions).toEqual(['fill', 'rename', 'duplicate', 'remove'])
    // 部分失败也能打开详情做已生成的题
    expect(partial.get('[data-action="open"]').attributes('disabled')).toBeUndefined()
  })

  it('失败卡给原因短句 + 重试；interrupted 用「上次生成中断」', async () => {
    quizSetsApi.listQuizSets.mockResolvedValue([
      set({ id: 'set-failed', status: 'failed', generated_count: 0, error_message: '没有可用资料' }),
      set({ id: 'set-interrupted', status: 'interrupted', generated_count: 0, error_message: null }),
    ])

    const { wrapper } = mountRail()
    await flushPromises()

    const cards = wrapper.findAll('.artifact-rail__card--failed')
    expect(cards).toHaveLength(2)
    expect(cards[0]?.get('.artifact-rail__meta').text()).toBe('没有可用资料')
    expect(cards[1]?.get('.artifact-rail__meta').text()).toBe('上次生成中断')

    // 失败卡不能做题（打开），能重试
    expect(cards[0]?.find('[data-action="open"]').exists()).toBe(true)
    expect(cards[0]?.get('[data-action="open"]').attributes('disabled')).toBeDefined()
    expect(cards[0]?.find('[data-action="retry"]').exists()).toBe(true)
    // 中断的只能重试 / 删除（§3 没有改名）
    expect(cards[1]?.find('[data-action="rename"]').exists()).toBe(false)
    expect(cards[1]?.find('[data-action="remove"]').exists()).toBe(true)
  })

  it('视频占位保留，且不可点', async () => {
    const { wrapper } = mountRail()
    await flushPromises()

    const locked = wrapper.get('[data-artifact="video"]')
    expect(locked.attributes('aria-disabled')).toBe('true')
    expect(locked.text()).toContain('占位')
    expect(locked.element.tagName).not.toBe('BUTTON')
  })
})

describe('产物区：生成', () => {
  it('确认表单 → 打 POST → 立刻出现灰卡（不等列表刷新）', async () => {
    quizSetsApi.createQuizSet.mockResolvedValue(
      set({ id: 'set-new', status: 'pending', generated_count: 0, completed_at: null }),
    )

    const { wrapper } = mountRail()
    await flushPromises()
    expect(quizSetsApi.listQuizSets).toHaveBeenCalledTimes(1)

    await wrapper.get('.artifact-rail__head .artifact-rail__generate').trigger('click')
    await flushPromises()

    const count = el<HTMLInputElement>('.quiz-generate__count')
    count.value = '4'
    count.dispatchEvent(new Event('input'))
    await flushPromises()
    // 难度下拉已经删掉（§5）：表单上不再有 .quiz-generate__difficulty
    expect(document.querySelector('.quiz-generate__difficulty')).toBeNull()
    el<HTMLButtonElement>('.quiz-generate__source:nth-child(2)').click()
    await flushPromises()
    el<HTMLButtonElement>('.quiz-generate__confirm').click()
    await flushPromises()

    expect(quizSetsApi.createQuizSet).toHaveBeenCalledWith('nb-1', {
      count: 4,
      source: 'past_exam',
      quizTypes: ['single_choice', 'fill_blank'],
    })
    // 表单收起，灰卡立刻在列表里 —— 这一条是旧实现（进度只活在前端内存）缺的
    expect(document.querySelector('.quiz-generate')).toBeNull()
    expect(quizSetsApi.listQuizSets).toHaveBeenCalledTimes(1)
    const generated = card(wrapper, 'generating')
    expect(generated.get('.artifact-rail__name-text').text()).toBe('正在生成…')
    expect(generated.text()).toContain('已生成 0/3')
  })

  it('建套卡失败时把原因摆出来，不偷偷塞一张灰卡', async () => {
    quizSetsApi.createQuizSet.mockRejectedValue(new Error('笔记本上没有可用资料'))

    const { wrapper } = mountRail()
    await flushPromises()
    await wrapper.get('.artifact-rail__head .artifact-rail__generate').trigger('click')
    await flushPromises()
    el<HTMLButtonElement>('.quiz-generate__confirm').click()
    await flushPromises()

    expect(wrapper.get('.artifact-rail__error').text()).toContain('笔记本上没有可用资料')
    expect(wrapper.find('.artifact-rail__card--generating').exists()).toBe(false)
  })

  it('生成表单里的资料来自当前笔记本（默认全选，取消一份就只提交剩下那份）', async () => {
    quizSetsApi.createQuizSet.mockResolvedValue(
      set({ id: 'set-new', status: 'pending', generated_count: 0, completed_at: null }),
    )

    const { wrapper } = mountRail()
    await flushPromises()
    // 笔记本详情里的文件是唯一来源（不再额外拉一次接口）
    useNotebooksStore().currentNotebook = {
      notebook_id: 'nb-1',
      title: '编译原理复习',
      created_at: '2026-11-25T10:00:00Z',
      files: [
        { file_id: 'f-lex', title: 'Chapter 02--词法分析.pdf', doc_type: 'pdf', chunk_count: 8, added_at: '2026-11-25T10:00:00Z' },
        { file_id: 'f-parse', title: 'Chapter 03--语法分析.pdf', doc_type: 'pdf', chunk_count: 6, added_at: '2026-11-25T10:00:00Z' },
      ],
    }
    await flushPromises()

    await wrapper.get('.artifact-rail__head .artifact-rail__generate').trigger('click')
    await flushPromises()

    const boxes = Array.from(
      document.querySelectorAll<HTMLInputElement>('.quiz-generate__file-input'),
    )
    expect(boxes.map((node) => node.dataset.fileId)).toEqual(['f-lex', 'f-parse'])
    expect(boxes.every((node) => node.checked)).toBe(true)

    boxes[1]!.click()
    await flushPromises()
    el<HTMLButtonElement>('.quiz-generate__confirm').click()
    await flushPromises()

    expect(quizSetsApi.createQuizSet).toHaveBeenCalledWith('nb-1', {
      count: 5,
      source: 'material',
      quizTypes: ['single_choice', 'fill_blank'],
      fileIds: ['f-lex'],
    })
  })
})

describe('产物区：卡片操作打对接口', () => {
  it('打开：跳到套卡详情页', async () => {
    quizSetsApi.listQuizSets.mockResolvedValue([set()])
    const { wrapper, router } = mountRail()
    await flushPromises()

    await wrapper.get('.artifact-rail__card--completed [data-action="open"]').trigger('click')
    await flushPromises()

    expect(router.currentRoute.value.fullPath).toBe('/quiz-sets/set-1')
  })

  it('改名：弹层按当前标题预填，确认后 PATCH 并更新卡片', async () => {
    quizSetsApi.listQuizSets.mockResolvedValue([set()])
    quizSetsApi.renameQuizSet.mockResolvedValue(set({ title: '期末冲刺 · 第三章' }))
    const { wrapper } = mountRail()
    await flushPromises()

    await clickAct(wrapper, 'completed', 'rename')

    const input = el<HTMLInputElement>('.text-input-dialog__input')
    expect(input.value).toBe('课件自测 · 11-25 22:03')
    input.value = '期末冲刺 · 第三章'
    input.dispatchEvent(new Event('input'))
    await flushPromises()
    el<HTMLButtonElement>('.text-input-dialog__button--confirm').click()
    await flushPromises()

    expect(quizSetsApi.renameQuizSet).toHaveBeenCalledWith('set-1', '期末冲刺 · 第三章')
    expect(wrapper.get('.artifact-rail__card--completed .artifact-rail__name-text').text()).toBe(
      '期末冲刺 · 第三章',
    )
  })

  it('重练：打 duplicate，新套卡插到最前', async () => {
    quizSetsApi.listQuizSets.mockResolvedValue([set()])
    quizSetsApi.duplicateQuizSet.mockResolvedValue(
      set({ id: 'set-clone', title: '课件自测 · 重练', origin: 'cloned' }),
    )
    const { wrapper } = mountRail()
    await flushPromises()

    await clickAct(wrapper, 'completed', 'duplicate')

    expect(quizSetsApi.duplicateQuizSet).toHaveBeenCalledWith('set-1')
    const cards = wrapper.findAll('.artifact-rail__card--completed')
    expect(cards).toHaveLength(2)
    expect(cards[0]?.text()).toContain('重练')
  })

  it('补全：打 fill-failures，卡片变回灰卡', async () => {
    quizSetsApi.listQuizSets.mockResolvedValue([
      set({ status: 'partial', generated_count: 2, failed_count: 1 }),
    ])
    quizSetsApi.fillQuizSetFailures.mockResolvedValue(
      set({ status: 'running', generated_count: 2, failed_count: 0, completed_at: null }),
    )
    const { wrapper } = mountRail()
    await flushPromises()

    await clickAct(wrapper, 'partial', 'fill')

    expect(quizSetsApi.fillQuizSetFailures).toHaveBeenCalledWith('set-1')
    expect(wrapper.find('.artifact-rail__card--partial').exists()).toBe(false)
    expect(wrapper.get('.artifact-rail__card--generating').text()).toContain('已生成 2/3')
  })

  it('重试：与补全打同一个动作端点（§4 只有 fill-failures）', async () => {
    quizSetsApi.listQuizSets.mockResolvedValue([
      set({ status: 'failed', generated_count: 0, error_message: 'JSON 被截断' }),
    ])
    quizSetsApi.fillQuizSetFailures.mockResolvedValue(
      set({ status: 'running', generated_count: 0, error_message: null, completed_at: null }),
    )
    const { wrapper } = mountRail()
    await flushPromises()

    await clickAct(wrapper, 'failed', 'retry')

    expect(quizSetsApi.fillQuizSetFailures).toHaveBeenCalledWith('set-1')
    expect(wrapper.find('.artifact-rail__card--failed').exists()).toBe(false)
  })

  it('删除：先确认再 DELETE，成功后卡片消失', async () => {
    quizSetsApi.listQuizSets.mockResolvedValue([set()])
    quizSetsApi.deleteQuizSet.mockResolvedValue(undefined)
    const { wrapper } = mountRail()
    await flushPromises()

    await clickAct(wrapper, 'completed', 'remove')
    expect(quizSetsApi.deleteQuizSet).not.toHaveBeenCalled()

    el<HTMLButtonElement>('.confirm-dialog__button--danger').click()
    await flushPromises()

    expect(quizSetsApi.deleteQuizSet).toHaveBeenCalledWith('set-1')
    expect(wrapper.find('.artifact-rail__card--completed').exists()).toBe(false)
    expect(wrapper.text()).toContain('这个笔记本还没有试题集')
  })

  it('动作失败时留下原因，卡片状态不变', async () => {
    quizSetsApi.listQuizSets.mockResolvedValue([set()])
    quizSetsApi.duplicateQuizSet.mockRejectedValue(new Error('无权访问该笔记本'))
    const { wrapper } = mountRail()
    await flushPromises()

    await clickAct(wrapper, 'completed', 'duplicate')

    expect(wrapper.get('.artifact-rail__error').text()).toContain('无权访问该笔记本')
    expect(wrapper.findAll('.artifact-rail__card--completed')).toHaveLength(1)
  })
})

describe('产物区：轮询', () => {
  it('有灰卡时每 2 秒刷一次列表，全终结就停', async () => {
    quizSetsApi.listQuizSets
      .mockResolvedValueOnce([set({ status: 'running', generated_count: 1, completed_at: null })])
      .mockResolvedValue([set({ status: 'completed' })])

    const { wrapper } = mountRail()
    await flushPromises()
    expect(quizSetsApi.listQuizSets).toHaveBeenCalledTimes(1)

    vi.advanceTimersByTime(2000)
    await flushPromises()
    expect(quizSetsApi.listQuizSets).toHaveBeenCalledTimes(2)
    expect(wrapper.find('.artifact-rail__card--completed').exists()).toBe(true)

    // 全终结：再走 6 秒也不该继续打接口
    vi.advanceTimersByTime(6000)
    await flushPromises()
    expect(quizSetsApi.listQuizSets).toHaveBeenCalledTimes(2)
  })

  it('全终结的列表一开始就不轮询', async () => {
    quizSetsApi.listQuizSets.mockResolvedValue([set()])
    mountRail()
    await flushPromises()

    vi.advanceTimersByTime(10000)
    await flushPromises()
    expect(quizSetsApi.listQuizSets).toHaveBeenCalledTimes(1)
  })

  it('切笔记本时停掉上一本的轮询，并改拉新本的套卡', async () => {
    quizSetsApi.listQuizSets.mockResolvedValue([
      set({ id: 'set-a', status: 'running', completed_at: null }),
    ])

    const { wrapper } = mountRail()
    await flushPromises()
    vi.advanceTimersByTime(2000)
    await flushPromises()
    expect(quizSetsApi.listQuizSets).toHaveBeenCalledTimes(2)

    useNotebooksStore().currentNotebookId = 'nb-2'
    await flushPromises()

    expect(quizSetsApi.listQuizSets).toHaveBeenLastCalledWith('nb-2')
    const calls = quizSetsApi.listQuizSets.mock.calls.length

    // 上一本的灰卡不该继续挂在新笔记本名下
    expect(wrapper.findAll('.artifact-rail__card--generating')).toHaveLength(1)
    vi.advanceTimersByTime(6000)
    await flushPromises()
    // 新本的列表里也是一张 running，所以轮询还在，但打的必须是 nb-2
    expect(quizSetsApi.listQuizSets.mock.calls.slice(calls).every((call) => call[0] === 'nb-2')).toBe(
      true,
    )
  })

  it('组件卸载后停止轮询', async () => {
    quizSetsApi.listQuizSets.mockResolvedValue([
      set({ status: 'running', completed_at: null }),
    ])
    const { wrapper } = mountRail()
    await flushPromises()

    wrapper.unmount()
    vi.advanceTimersByTime(10000)
    await flushPromises()
    expect(quizSetsApi.listQuizSets).toHaveBeenCalledTimes(1)
  })
})

describe('产物区：空态与失败态', () => {
  it('没有套卡时给空态文案与生成按钮', async () => {
    const { wrapper } = mountRail()
    await flushPromises()

    expect(wrapper.get('.artifact-rail__empty').text()).toContain('还没有试题集')
    expect(wrapper.get('.artifact-rail__empty .artifact-rail__generate').attributes('disabled')).toBe(
      undefined,
    )
  })

  it('没有当前笔记本时不发请求，只提示先选笔记本', async () => {
    const { wrapper } = mountRail(null)
    await flushPromises()

    expect(quizSetsApi.listQuizSets).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('先选一个笔记本')
    expect(
      wrapper.get('.artifact-rail__head .artifact-rail__generate').attributes('disabled'),
    ).toBeDefined()
  })

  it('列表失败时给出原因，重试能自愈', async () => {
    let reject: (error: Error) => void = () => {}
    quizSetsApi.listQuizSets.mockReturnValueOnce(
      new Promise((_resolve, rej) => {
        reject = rej
      }),
    )
    const { wrapper } = mountRail()
    await flushPromises()
    expect(wrapper.text()).toContain('试题集加载中')

    reject(new Error('网络异常'))
    await flushPromises()
    expect(wrapper.get('.artifact-rail__error').text()).toContain('网络异常')

    quizSetsApi.listQuizSets.mockResolvedValue([set()])
    await wrapper.get('.artifact-rail__error .artifact-rail__link').trigger('click')
    await flushPromises()
    expect(wrapper.findAll('.artifact-rail__card--completed')).toHaveLength(1)
  })
})