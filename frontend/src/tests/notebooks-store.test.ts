// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

const api = vi.hoisted(() => ({
  listNotebooks: vi.fn(),
  createNotebook: vi.fn(),
  getNotebook: vi.fn(),
  renameNotebook: vi.fn(),
  deleteNotebook: vi.fn(),
}))

vi.mock('../api/notebooks', () => api)

import { useNotebooksStore } from '../stores/notebooks'
import type { NotebookDetail, NotebookSummary } from '../api/notebooks'

function summary(patch: Partial<NotebookSummary> = {}): NotebookSummary {
  return {
    notebook_id: 'nb-1',
    title: '操作系统复习',
    created_at: '2026-11-17T08:00:00Z',
    updated_at: '2026-11-17T09:00:00Z',
    file_count: 2,
    ...patch,
  }
}

function detail(patch: Partial<NotebookDetail> = {}): NotebookDetail {
  return {
    notebook_id: 'nb-1',
    title: '操作系统复习',
    created_at: '2026-11-17T08:00:00Z',
    files: [
      {
        file_id: 'f-1',
        title: 'os-ch3.docx',
        doc_type: 'docx',
        chunk_count: 3,
        added_at: '2026-11-17T08:10:00Z',
      },
    ],
    ...patch,
  }
}

describe('notebooks store', () => {
  beforeEach(() => {
    localStorage.clear()
    setActivePinia(createPinia())
    api.listNotebooks.mockReset().mockResolvedValue([])
    api.createNotebook.mockReset()
    api.getNotebook.mockReset()
    api.renameNotebook.mockReset()
    api.deleteNotebook.mockReset()
  })

  it('fetchNotebooks 填充列表', async () => {
    api.listNotebooks.mockResolvedValue([summary(), summary({ notebook_id: 'nb-2', title: '数据结构' })])

    const store = useNotebooksStore()
    await store.fetchNotebooks()

    expect(store.notebooks).toHaveLength(2)
    expect(store.hasNotebooks).toBe(true)
    expect(store.isLoading).toBe(false)
    expect(store.errorMessage).toBeNull()
  })

  it('列表加载失败时给出可读文案且不抛异常', async () => {
    api.listNotebooks.mockRejectedValue(new Error('请求失败（HTTP 500）'))

    const store = useNotebooksStore()
    await store.fetchNotebooks()

    expect(store.notebooks).toEqual([])
    expect(store.errorMessage).toBe('请求失败（HTTP 500）')
    expect(store.isLoading).toBe(false)
  })

  it('createNotebook 把新笔记本插到最前面并返回摘要，空标题不发请求', async () => {
    api.createNotebook.mockResolvedValue(summary({ notebook_id: 'nb-9', title: '新笔记本' }))

    const store = useNotebooksStore()
    store.notebooks = [summary()]

    await expect(store.createNotebook('   ')).resolves.toBeNull()
    expect(api.createNotebook).not.toHaveBeenCalled()

    // 返回创建结果本身，列表页据此直接打开新笔记本
    await expect(store.createNotebook('  新笔记本  ')).resolves.toMatchObject({
      notebook_id: 'nb-9',
      title: '新笔记本',
    })
    expect(api.createNotebook).toHaveBeenCalledWith('新笔记本')
    expect(store.notebooks.map((notebook) => notebook.notebook_id)).toEqual(['nb-9', 'nb-1'])
  })

  it('fetchNotebook 填充当前笔记本与文件列表', async () => {
    api.getNotebook.mockResolvedValue(detail())

    const store = useNotebooksStore()
    await store.fetchNotebook('nb-1')

    expect(store.currentNotebookId).toBe('nb-1')
    expect(store.currentNotebook?.title).toBe('操作系统复习')
    expect(store.files).toHaveLength(1)
    expect(store.files[0]?.title).toBe('os-ch3.docx')
    expect(store.isLoadingDetail).toBe(false)
  })

  it('renameNotebook 同步更新列表卡片与当前详情', async () => {
    api.renameNotebook.mockResolvedValue({
      notebook_id: 'nb-1',
      title: '操作系统（新）',
      updated_at: '2026-11-17T12:00:00Z',
    })

    const store = useNotebooksStore()
    store.notebooks = [summary()]
    store.currentNotebook = detail()

    await expect(store.renameNotebook('nb-1', '操作系统（新）')).resolves.toBe(true)

    expect(store.notebooks[0]?.title).toBe('操作系统（新）')
    expect(store.currentNotebook?.title).toBe('操作系统（新）')
    expect(store.currentNotebook?.files).toHaveLength(1)
  })

  it('deleteNotebook 从列表移除；删的是当前笔记本时清空工作区状态', async () => {
    api.deleteNotebook.mockResolvedValue(undefined)

    const store = useNotebooksStore()
    store.notebooks = [summary(), summary({ notebook_id: 'nb-2' })]
    await store.fetchNotebook('nb-1')

    await expect(store.deleteNotebook('nb-1')).resolves.toBe(true)

    expect(store.notebooks.map((notebook) => notebook.notebook_id)).toEqual(['nb-2'])
    expect(store.currentNotebook).toBeNull()
    expect(store.currentNotebookId).toBeNull()
    expect(api.deleteNotebook).toHaveBeenCalledWith('nb-1')
  })

  it('写操作失败时保留原有状态并记录错误', async () => {
    api.deleteNotebook.mockRejectedValue(new Error('笔记本不存在'))

    const store = useNotebooksStore()
    store.notebooks = [summary()]

    await expect(store.deleteNotebook('nb-1')).resolves.toBe(false)

    expect(store.notebooks).toHaveLength(1)
    expect(store.errorMessage).toBe('笔记本不存在')
    expect(store.isSaving).toBe(false)
  })
})
