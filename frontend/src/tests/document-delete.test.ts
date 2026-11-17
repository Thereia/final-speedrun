// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'

const api = vi.hoisted(() => ({
  listDocuments: vi.fn(),
  uploadDocument: vi.fn(),
  deleteDocument: vi.fn(),
  searchDocuments: vi.fn(),
}))

vi.mock('../api/documents', () => api)

import DocumentList from '../components/DocumentPanel/DocumentList.vue'
import { useDocumentsStore } from '../stores/documents'
import type { Document } from '../types'

function makeDoc(id: string, title: string): Document {
  return {
    document_id: id,
    title,
    category: '课件',
    doc_type: 'pdf',
    chunk_count: 3,
    created_at: null,
  }
}

describe('文档删除', () => {
  beforeEach(() => {
    localStorage.clear()
    setActivePinia(createPinia())
    api.listDocuments.mockReset().mockResolvedValue({ documents: [], total: 0 })
    api.deleteDocument.mockReset()
    vi.spyOn(window, 'confirm').mockReturnValue(true)
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('二次确认后调用 DELETE，并把该项从列表与选中集合里移除', async () => {
    api.deleteDocument.mockResolvedValue(undefined)
    const store = useDocumentsStore()
    store.documents = [makeDoc('d1', '数据结构'), makeDoc('d2', '算法')]
    store.selectedIds = new Set(['d1'])

    const wrapper = mount(DocumentList)
    expect(wrapper.findAll('.doc-list__item')).toHaveLength(2)

    await wrapper.get('[aria-label="删除 数据结构"]').trigger('click')
    await flushPromises()

    expect(window.confirm).toHaveBeenCalledTimes(1)
    expect(api.deleteDocument).toHaveBeenCalledWith('d1')
    expect(store.documents.map((doc) => doc.document_id)).toEqual(['d2'])
    expect(store.selectedIds.has('d1')).toBe(false)
    expect(wrapper.findAll('.doc-list__item')).toHaveLength(1)
    expect(wrapper.text()).not.toContain('数据结构')
    // 只做本地移除，不整页/整列表重拉
    expect(api.listDocuments).not.toHaveBeenCalled()
  })

  it('取消确认时既不调接口也不移除', async () => {
    vi.mocked(window.confirm).mockReturnValue(false)
    const store = useDocumentsStore()
    store.documents = [makeDoc('d1', '数据结构')]

    const wrapper = mount(DocumentList)
    await wrapper.get('[aria-label="删除 数据结构"]').trigger('click')
    await flushPromises()

    expect(api.deleteDocument).not.toHaveBeenCalled()
    expect(store.documents).toHaveLength(1)
    expect(wrapper.findAll('.doc-list__item')).toHaveLength(1)
  })

  it('删除失败时保留列表并给出可见提示', async () => {
    api.deleteDocument.mockRejectedValue(new Error('文档不存在或无权访问'))
    const store = useDocumentsStore()
    store.documents = [makeDoc('d1', '数据结构'), makeDoc('d2', '算法')]

    const wrapper = mount(DocumentList)
    await wrapper.get('[aria-label="删除 数据结构"]').trigger('click')
    await flushPromises()

    expect(store.documents).toHaveLength(2)
    expect(wrapper.findAll('.doc-list__item')).toHaveLength(2)
    expect(wrapper.get('[role="alert"]').text()).toContain('文档不存在或无权访问')
  })
})
