// @vitest-environment jsdom
/**
 * 资料面板里的知识点折叠区（Q2 §5）。
 *
 * 钉三件事：默认收起、展开才拉一次（不是每次渲染都拉）、六种状态各显示各的话。
 * 状态判定本身在 `lib/file-knowledge-points.ts`，这里只验模板有没有把它渲染出来——
 * 两处都测一遍是刻意的：判定对、模板接错，用户看到的还是错的。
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

vi.mock('../api/files', () => filesApi)
vi.mock('../api/notebooks', () => notebooksApi)

import FilePanel from '../components/FilePanel/index.vue'
import { useNotebooksStore } from '../stores/notebooks'
import type { NotebookDetail } from '../api/notebooks'
import type { FileKnowledgePoints } from '../api/files'

function detail(): NotebookDetail {
  return {
    notebook_id: 'nb-1',
    title: '操作系统复习',
    created_at: '2026-11-17T08:00:00Z',
    files: [
      {
        file_id: 'f-1',
        title: 'os-0.docx',
        doc_type: 'docx',
        chunk_count: 3,
        added_at: '2026-11-17T08:10:00Z',
        category: 'material',
        is_enabled: true,
      },
      {
        file_id: 'f-2',
        title: '试卷.pdf',
        doc_type: 'pdf',
        chunk_count: 0,
        added_at: '2026-11-17T08:10:00Z',
        category: 'exam',
        is_enabled: true,
      },
    ],
  }
}

function points(overrides: Partial<FileKnowledgePoints> = {}): FileKnowledgePoints {
  return {
    status: 'ok',
    truncated: false,
    points: [],
    batch_total: 0,
    batch_done: 0,
    ...overrides,
  }
}

async function mountPanel() {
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

async function expand(wrapper: Awaited<ReturnType<typeof mountPanel>>): Promise<void> {
  const entry = wrapper.get('[data-file-id="f-1"]')
  const details = entry.get('details')
  await details.get('summary').trigger('click')
  // jsdom 不会自己切 `open`，手动设上去再派发一次 toggle（模板靠 toggle 触发加载）
  ;(details.element as HTMLDetailsElement).open = true
  await details.trigger('toggle')
  await flushPromises()
}

beforeEach(() => {
  vi.clearAllMocks()
  notebooksApi.getNotebook.mockResolvedValue(detail())
  notebooksApi.listNotebooks.mockResolvedValue([])
  filesApi.fetchFileKnowledgePoints.mockResolvedValue(points())
})

describe('折叠区：默认收起，展开才拉', () => {
  it('默认收起，且没有请求', async () => {
    const wrapper = await mountPanel()

    const details = wrapper.get('[data-file-id="f-1"] details')
    expect((details.element as HTMLDetailsElement).open).toBe(false)
    expect(filesApi.fetchFileKnowledgePoints).not.toHaveBeenCalled()
    expect(details.text()).toContain('这份资料的知识点')
  })

  it('试卷不给折叠区（试卷不切块、没有文件级清单）', async () => {
    const wrapper = await mountPanel()

    // 行还在（试卷也要能移除），但没有那一段折叠区
    expect(wrapper.find('[data-file-id="f-2"]').exists()).toBe(true)
    expect(wrapper.find('[data-file-id="f-2"] details').exists()).toBe(false)
  })

  it('展开后拉一次并显示条数；再关再开不重复拉', async () => {
    filesApi.fetchFileKnowledgePoints.mockResolvedValue(
      points({
        points: [
          { point: '正则表达式', chapter: '第1章 词法分析', page: 3 },
          { point: 'DFA 最小化', chapter: '未标注', page: null },
        ],
      }),
    )
    const wrapper = await mountPanel()

    await expand(wrapper)
    expect(filesApi.fetchFileKnowledgePoints).toHaveBeenCalledTimes(1)
    expect(filesApi.fetchFileKnowledgePoints).toHaveBeenCalledWith('nb-1', 'f-1')
    const text = wrapper.get('[data-file-id="f-1"]').text()
    expect(text).toContain('这份资料的知识点（2）')
    expect(text).toContain('正则表达式')
    expect(text).toContain('第1章 词法分析 · 第 3 页')
    // 「未标注」不当章名显示，只剩页码（这里 page=null，所以整条不显示）
    expect(text).not.toContain('未标注')

    // 关掉再打开：缓存命中，不重复请求
    const details = wrapper.get('[data-file-id="f-1"] details')
    ;(details.element as HTMLDetailsElement).open = false
    await details.trigger('toggle')
    await expand(wrapper)
    expect(filesApi.fetchFileKnowledgePoints).toHaveBeenCalledTimes(1)
  })
})

describe('折叠区：状态各有各的话', () => {
  it('扫描件说「没有可提取的文字」', async () => {
    filesApi.fetchFileKnowledgePoints.mockResolvedValue(
      points({ status: 'no_text_layer' }),
    )
    const wrapper = await mountPanel()

    await expand(wrapper)

    expect(wrapper.get('[data-file-id="f-1"]').text()).toContain(
      '这份资料没有可提取的文字（扫描件），不会用它出题',
    )
  })

  it('截断时如实说只整理了前 10 批', async () => {
    filesApi.fetchFileKnowledgePoints.mockResolvedValue(
      points({ truncated: true, points: [{ point: 'a', chapter: '未标注', page: 1 }] }),
    )
    const wrapper = await mountPanel()

    await expand(wrapper)

    expect(wrapper.get('[data-file-id="f-1"]').text()).toContain('仅整理了前 10 批')
  })

  it('在途显示「正在整理这份资料的知识点（1/3）」，哪怕 status 是 failed', async () => {
    filesApi.fetchFileKnowledgePoints.mockResolvedValue(
      points({ status: 'failed', batch_total: 3, batch_done: 1 }),
    )
    const wrapper = await mountPanel()

    await expand(wrapper)

    const text = wrapper.get('[data-file-id="f-1"]').text()
    expect(text).toContain('正在整理这份资料的知识点（1/3）')
    // 在途 ≠ 失败：不许同时显示「上次整理没有成功」
    expect(text).not.toContain('上次整理没有成功')
  })

  it('参考题：这个点以前考过的真题挂在短语后面（S5）', async () => {
    filesApi.fetchFileKnowledgePoints.mockResolvedValue(
      points({
        points: [
          {
            point: '正则表达式',
            chapter: '第1章 词法分析',
            page: 3,
            point_id: 'p-1',
            reference_questions: [
              { number: 3, sub_number: 2, page_from: 2, file_name: '2024期末.pdf' },
            ],
          },
          // 没有参考题的点：整条不摆一行空的「真题」
          { point: 'DFA 最小化', chapter: '第1章 词法分析', page: 9, point_id: 'p-2' },
        ],
      }),
    )
    const wrapper = await mountPanel()

    await expand(wrapper)

    const refs = wrapper.findAll('.file-panel__points-references')
    expect(refs).toHaveLength(1)
    expect(refs[0]?.text()).toBe('真题 2024期末 第 3 题(2)')
  })

  it('还没提炼过就说下次出题时整理，不演成「已整理」', async () => {
    filesApi.fetchFileKnowledgePoints.mockResolvedValue(points({ status: 'missing' }))
    const wrapper = await mountPanel()

    await expand(wrapper)

    const text = wrapper.get('[data-file-id="f-1"]').text()
    expect(text).toContain('第一次用它出题时会整理')
    expect(text).not.toContain('知识点（0）')
  })

  it('取不到时不挡住面板，只说这一块取不到', async () => {
    filesApi.fetchFileKnowledgePoints.mockRejectedValue(new Error('500'))
    const wrapper = await mountPanel()

    await expand(wrapper)

    const text = wrapper.get('[data-file-id="f-1"]').text()
    expect(text).toContain('取不到这份资料的知识点')
    // 文件本身的移除按钮照旧可用（`get` 找不到就会抛，所以这一句就是断言）
    expect(wrapper.get('[data-file-id="f-1"] .file-panel__remove').text()).toBe('移除')
  })
})
