// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'

const filesApi = vi.hoisted(() => ({
  downloadFileBlob: vi.fn(),
  uploadNotebookFile: vi.fn(),
  deleteNotebookFile: vi.fn(),
  setNotebookFileEnabled: vi.fn(),
  fetchFilePageImages: vi.fn(),
}))
vi.mock('../api/files', () => filesApi)

import SourceViewer from '../components/SourceViewer/index.vue'
import { useNotebooksStore } from '../stores/notebooks'
import { usePreviewStore } from '../stores/preview'

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  // 默认「这份文件没抽过图」：老用例看到的页头与以前一样（不显示张数）
  filesApi.fetchFilePageImages.mockResolvedValue({ scanned: false, pages: [] })
  vi.stubGlobal('URL', {
    ...URL,
    createObjectURL: vi.fn(() => 'blob:test'),
    revokeObjectURL: vi.fn(),
  })
  const notebooks = useNotebooksStore()
  notebooks.currentNotebook = {
    notebook_id: 'nb-1',
    title: '编译原理',
    created_at: '2026-11-17T08:00:00Z',
    files: [
      {
        file_id: 'live-id',
        title: '讲义.pdf',
        doc_type: 'pdf',
        chunk_count: 3,
        added_at: '2026-11-17T08:10:00Z',
      },
    ],
  }
})

describe('原文查看器', () => {
  it('file_id 失效时按文件名找回，并提示已重新定位', async () => {
    filesApi.downloadFileBlob
      .mockRejectedValueOnce(new Error('404'))
      .mockResolvedValueOnce(new Blob(['pdf']))

    const preview = usePreviewStore()
    preview.open({ notebookId: 'nb-1', fileId: 'dead-id', title: '讲义.pdf', page: 12 })

    const wrapper = mount(SourceViewer)
    await flushPromises()

    expect(filesApi.downloadFileBlob).toHaveBeenNthCalledWith(1, 'nb-1', 'dead-id')
    expect(filesApi.downloadFileBlob).toHaveBeenNthCalledWith(2, 'nb-1', 'live-id')
    expect(wrapper.text()).toContain('已按文件名重新定位')
    expect(wrapper.find('.source-viewer__frame').attributes('src')).toContain('#page=12')
  })

  it('找不到同名文件时给出明确失败原因', async () => {
    filesApi.downloadFileBlob.mockRejectedValue(new Error('404'))

    const preview = usePreviewStore()
    preview.open({ notebookId: 'nb-1', fileId: 'dead-id', title: '已删除.pdf', page: null })

    const wrapper = mount(SourceViewer)
    await flushPromises()

    expect(wrapper.text()).toContain('原文件已不在这个笔记本里')
  })
})

describe('页头的「N 张图」（S2）', () => {
  it('这一页有图时在页码后面补一句', async () => {
    filesApi.downloadFileBlob.mockResolvedValue(new Blob(['pdf']))
    filesApi.fetchFilePageImages.mockResolvedValue({
      scanned: true,
      pages: [
        { page_number: 12, count: 2 },
        { page_number: 13, count: 1 },
      ],
    })

    const preview = usePreviewStore()
    preview.open({ notebookId: 'nb-1', fileId: 'live-id', title: '讲义.pdf', page: 12 })

    const wrapper = mount(SourceViewer)
    await flushPromises()

    expect(filesApi.fetchFilePageImages).toHaveBeenCalledWith('nb-1', 'live-id')
    expect(wrapper.find('.source-viewer__page').text()).toBe('第 12 页 · 2 张图')
  })

  it('这一页没图时不显示 0 张', async () => {
    filesApi.downloadFileBlob.mockResolvedValue(new Blob(['pdf']))
    filesApi.fetchFilePageImages.mockResolvedValue({
      scanned: true,
      pages: [{ page_number: 13, count: 1 }],
    })

    const preview = usePreviewStore()
    preview.open({ notebookId: 'nb-1', fileId: 'live-id', title: '讲义.pdf', page: 12 })

    const wrapper = mount(SourceViewer)
    await flushPromises()

    expect(wrapper.find('.source-viewer__page').text()).toBe('第 12 页')
  })

  it('老文件（没抽过图）什么都不显示', async () => {
    filesApi.downloadFileBlob.mockResolvedValue(new Blob(['pdf']))
    filesApi.fetchFilePageImages.mockResolvedValue({ scanned: false, pages: [] })

    const preview = usePreviewStore()
    preview.open({ notebookId: 'nb-1', fileId: 'live-id', title: '讲义.pdf', page: 12 })

    const wrapper = mount(SourceViewer)
    await flushPromises()

    expect(wrapper.find('.source-viewer__page').text()).toBe('第 12 页')
  })

  it('接口失败不影响原文预览本身', async () => {
    filesApi.downloadFileBlob.mockResolvedValue(new Blob(['pdf']))
    filesApi.fetchFilePageImages.mockRejectedValue(new Error('500'))

    const preview = usePreviewStore()
    preview.open({ notebookId: 'nb-1', fileId: 'live-id', title: '讲义.pdf', page: 12 })

    const wrapper = mount(SourceViewer)
    await flushPromises()

    expect(wrapper.find('.source-viewer__page').text()).toBe('第 12 页')
    expect(wrapper.find('.source-viewer__frame').exists()).toBe(true)
  })
})
