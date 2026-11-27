// @vitest-environment jsdom
/**
 * 灰卡上的「正在整理这份资料的知识点（1/3）」（Q2 §5）。
 *
 * 为什么这一条必须存在：第一次用一份资料出题时要现场提炼知识点，几十秒里卡片只会
 * 显示「已生成 0/3」，用户看到的是「卡住了」。把这件事说出来是这一层唯一的理由——
 * 所以钉的就是「什么条件下换那句话、什么条件下不换」。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { flushPromises, mount } from '@vue/test-utils'

const quizSetsApi = vi.hoisted(() => ({
  listQuizSets: vi.fn(),
  createQuizSet: vi.fn(),
  getQuizSet: vi.fn(),
  renameQuizSet: vi.fn(),
  fillQuizSetFailures: vi.fn(),
  duplicateQuizSet: vi.fn(),
  deleteQuizSet: vi.fn(),
}))
const filesApi = vi.hoisted(() => ({
  fetchFileKnowledgePoints: vi.fn(),
}))

vi.mock('../api/quiz-sets', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/quiz-sets')>()),
  ...quizSetsApi,
}))
vi.mock('../api/files', () => filesApi)

import ArtifactRail from '../components/ArtifactRail/index.vue'
import { routes } from '../router'
import type { QuizSet } from '../api/quiz-sets'
import type { FileKnowledgePoints } from '../api/files'

function set(patch: Partial<QuizSet> = {}): QuizSet {
  return {
    id: 'set-1',
    notebook_id: 'nb-1',
    title: '',
    source: 'material',
    difficulty: null,
    requested_count: 3,
    generated_count: 0,
    failed_count: 0,
    status: 'running',
    origin: 'generated',
    error_message: null,
    auto_retries_used: 0,
    created_at: '2026-11-25T14:00:00Z',
    started_at: '2026-11-25T14:00:00Z',
    completed_at: null,
    source_file_ids: ['f-1'],
    ...patch,
  }
}

function points(overrides: Partial<FileKnowledgePoints> = {}): FileKnowledgePoints {
  return {
    status: 'failed',
    truncated: false,
    points: [],
    batch_total: 0,
    batch_done: 0,
    ...overrides,
  }
}

function mountRail() {
  localStorage.setItem('notebook_active_id', 'nb-1')
  const pinia = createPinia()
  setActivePinia(pinia)
  const router = createRouter({ history: createMemoryHistory(), routes })
  const wrapper = mount(ArtifactRail, { global: { plugins: [pinia, router] } })
  return wrapper
}

beforeEach(() => {
  localStorage.clear()
  vi.clearAllMocks()
  quizSetsApi.listQuizSets.mockResolvedValue([])
  vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
})

afterEach(() => {
  vi.useRealTimers()
  document.body.innerHTML = ''
})

describe('灰卡上的提炼进度', () => {
  it('有一份资料正在整理时，把「已生成 0/3」换成「正在整理这份资料的知识点（1/3）」', async () => {
    quizSetsApi.listQuizSets.mockResolvedValue([set()])
    filesApi.fetchFileKnowledgePoints.mockResolvedValue(
      points({ batch_total: 3, batch_done: 1 }),
    )

    const wrapper = mountRail()
    await flushPromises()
    await flushPromises()

    expect(filesApi.fetchFileKnowledgePoints).toHaveBeenCalledWith('nb-1', 'f-1')
    const text = wrapper.get('.artifact-rail__card--generating').text()
    expect(text).toContain('正在整理这份资料的知识点（1/3）')
    // 那一句替换掉进度，不是叠在上面
    expect(text).not.toContain('已生成 0/3')
  })

  it('没有在整理的资料时照旧显示「已生成 x/y」', async () => {
    quizSetsApi.listQuizSets.mockResolvedValue([set({ generated_count: 1 })])
    filesApi.fetchFileKnowledgePoints.mockResolvedValue(points({ batch_total: 3, batch_done: 3 }))

    const wrapper = mountRail()
    await flushPromises()
    await flushPromises()

    const text = wrapper.get('.artifact-rail__card--generating').text()
    expect(text).toContain('已生成 1/3')
    expect(text).not.toContain('正在整理')
  })

  it('没有勾资料（source_file_ids 为空）时不去查，也不显示那句', async () => {
    quizSetsApi.listQuizSets.mockResolvedValue([set({ source_file_ids: [] })])

    const wrapper = mountRail()
    await flushPromises()
    await flushPromises()

    expect(filesApi.fetchFileKnowledgePoints).not.toHaveBeenCalled()
    expect(wrapper.get('.artifact-rail__card--generating').text()).toContain('已生成 0/3')
  })

  it('多份同时整理时取总批数最多的那份（这一轮还要多久）', async () => {
    quizSetsApi.listQuizSets.mockResolvedValue([set({ source_file_ids: ['f-1', 'f-2'] })])
    filesApi.fetchFileKnowledgePoints
      .mockResolvedValueOnce(points({ batch_total: 2, batch_done: 1 }))
      .mockResolvedValueOnce(points({ batch_total: 5, batch_done: 2 }))

    const wrapper = mountRail()
    await flushPromises()
    await flushPromises()

    expect(wrapper.get('.artifact-rail__card--generating').text()).toContain(
      '正在整理这份资料的知识点（2/5）',
    )
  })

  it('查进度失败不影响卡片：照旧显示已生成 x/y', async () => {
    quizSetsApi.listQuizSets.mockResolvedValue([set()])
    filesApi.fetchFileKnowledgePoints.mockRejectedValue(new Error('500'))

    const wrapper = mountRail()
    await flushPromises()
    await flushPromises()

    expect(wrapper.get('.artifact-rail__card--generating').text()).toContain('已生成 0/3')
  })
})
