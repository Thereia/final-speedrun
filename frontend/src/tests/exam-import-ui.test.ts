// @vitest-environment jsdom
/**
 * 试卷导入结果那一行（P2 §7）与题目出处那一行。
 *
 * 判定本身在 `lib/exam-import.ts`（那边有完整用例），这里只验**模板有没有接上**：
 * 判定对、模板接错，用户看到的还是错的。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'

const filesApi = vi.hoisted(() => ({
  uploadNotebookFile: vi.fn(),
  deleteNotebookFile: vi.fn(),
  setNotebookFileEnabled: vi.fn(),
  fetchFileKnowledgePoints: vi.fn(),
}))
const notebooksApi = vi.hoisted(() => ({
  listNotebooks: vi.fn(),
  createNotebook: vi.fn(),
  getNotebook: vi.fn(),
  renameNotebook: vi.fn(),
  deleteNotebook: vi.fn(),
}))
const quizzesApi = vi.hoisted(() => ({ submitQuizAnswer: vi.fn() }))

vi.mock('../api/files', () => filesApi)
vi.mock('../api/notebooks', () => notebooksApi)
vi.mock('../api/quizzes', () => quizzesApi)

import FilePanel from '../components/FilePanel/index.vue'
import QuizSetQuestion from '../components/QuizSetQuestion.vue'
import { useNotebooksStore } from '../stores/notebooks'
import type { NotebookDetail } from '../api/notebooks'
import type { QuizSetQuestion as QuizSetQuestionModel } from '../api/quiz-sets'

function detail(overrides: Partial<NotebookDetail['files'][number]> = {}): NotebookDetail {
  return {
    notebook_id: 'nb-1',
    title: '编译原理复习',
    created_at: '2026-11-17T08:00:00Z',
    files: [
      {
        file_id: 'f-exam',
        title: '期中试卷.pdf',
        doc_type: 'pdf',
        chunk_count: 0,
        added_at: '2026-11-17T08:10:00Z',
        category: 'exam',
        is_enabled: true,
        exam_layout: 'by_question',
        exam_question_count: 12,
        exam_page_count: 4,
        exam_classified_count: 9,
        exam_unclassified_count: 3,
        ...overrides,
      },
    ],
  }
}

async function mountPanel(): Promise<ReturnType<typeof mount>> {
  const pinia = createPinia()
  setActivePinia(pinia)
  const notebooksStore = useNotebooksStore()
  await notebooksStore.fetchNotebook('nb-1')
  const wrapper = mount(FilePanel, {
    props: { notebookId: 'nb-1' },
    global: { plugins: [pinia] },
  })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  vi.clearAllMocks()
  notebooksApi.listNotebooks.mockResolvedValue([])
  filesApi.fetchFileKnowledgePoints.mockResolvedValue({
    status: 'missing',
    truncated: false,
    points: [],
    batch_total: 0,
    batch_done: 0,
  })
})

describe('文件详情：试卷导入成什么样', () => {
  it('按题导入显示题数，并在未归类多时给一行提示', async () => {
    notebooksApi.getNotebook.mockResolvedValue(detail())
    const wrapper = await mountPanel()

    const entry = wrapper.get('[data-file-id="f-exam"]')
    expect(entry.text()).toContain('已按题导入 12 题')
    expect(entry.text()).toContain('有 3 道题没对上知识点')
  })

  it('按页导入显示页数', async () => {
    notebooksApi.getNotebook.mockResolvedValue(
      detail({ exam_layout: 'by_page', exam_question_count: 0 }),
    )
    const wrapper = await mountPanel()

    expect(wrapper.get('[data-file-id="f-exam"]').text()).toContain('按页导入，共 4 页')
  })

  it('还没切过时只说「下次出题时会整理」', async () => {
    notebooksApi.getNotebook.mockResolvedValue(
      detail({ exam_layout: null, exam_question_count: 0 }),
    )
    const wrapper = await mountPanel()

    expect(wrapper.get('[data-file-id="f-exam"]').text()).toContain(
      '下次用它出题时会整理成题目',
    )
  })
})

describe('题目：出处那一行', () => {
  function question(
    overrides: Partial<QuizSetQuestionModel> = {},
  ): QuizSetQuestionModel {
    return {
      id: 'q1',
      question: '简述 DFA 与 NFA 的等价性。',
      difficulty: null,
      options: ['一', '二'],
      latest_attempt: null,
      knowledge_point_id: null,
      ...overrides,
    }
  }

  function mountQuestion(model: QuizSetQuestionModel) {
    return mount(QuizSetQuestion, {
      props: {
        question: model,
        notebookId: 'nb-1',
        quizType: 'past_exam_quiz' as const,
        index: 1,
      },
    })
  }

  it('按题出题的卷显示「来自第 3 题（第 2 问）」', () => {
    const wrapper = mountQuestion(
      question({ source_question_label: '第 3 题（第 2 问）', source_pages: [2] }),
    )
    expect(wrapper.text()).toContain('来自第 3 题（第 2 问）')
  })

  it('按页出题的卷退回页码', () => {
    const wrapper = mountQuestion(question({ source_pages: [2] }))
    expect(wrapper.text()).toContain('来自第 2 页')
  })

  it('没有出处就一行都不显示（老题不被编造出来处）', () => {
    const wrapper = mountQuestion(question())
    expect(wrapper.find('.quiz-set-question__source').exists()).toBe(false)
  })
})
