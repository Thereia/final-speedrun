// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'

const filesApi = vi.hoisted(() => ({
  downloadFileBlob: vi.fn(),
  uploadNotebookFile: vi.fn(),
  deleteNotebookFile: vi.fn(),
  setNotebookFileEnabled: vi.fn(),
}))
vi.mock('../api/files', () => filesApi)

import SourceViewer from '../components/SourceViewer/index.vue'
import { useNotebooksStore } from '../stores/notebooks'
import { usePreviewStore } from '../stores/preview'

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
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
