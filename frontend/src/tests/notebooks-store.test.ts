// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

const api = vi.hoisted(() => ({
  listNotebooks: vi.fn(),
  createNotebook: vi.fn(),
  getNotebook: vi.fn(),
  updateNotebook: vi.fn(),
  deleteNotebook: vi.fn(),
}))
const chatApi = vi.hoisted(() => ({
  streamNotebookChat: vi.fn(),
  loadNotebookMessages: vi.fn(),
}))

vi.mock('../api/notebooks', () => api)
vi.mock('../api/chat', () => chatApi)

import { useNotebooksStore, ACTIVE_NOTEBOOK_KEY } from '../stores/notebooks'
import { ApiRequestError } from '../api/index'
import type { NotebookDetail, NotebookSummary } from '../api/notebooks'

function summary(patch: Partial<NotebookSummary> = {}): NotebookSummary {
  return {
    notebook_id: 'nb-1',
    title: '操作系统复习',
    created_at: '2026-11-17T08:00:00Z',
    updated_at: '2026-11-17T09:00:00Z',
    last_message_at: '2026-11-17T09:30:00Z',
    file_count: 2,
    message_count: 4,
    is_pinned: false,
    is_archived: false,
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

const HISTORY = [
  { role: 'user' as const, content: '问', created_at: '2026-11-17T08:00:00Z', sources: null },
  { role: 'assistant' as const, content: '答', created_at: '2026-11-17T08:01:00Z', sources: null },
]

describe('notebooks store：列表与单本', () => {
  beforeEach(() => {
    localStorage.clear()
    setActivePinia(createPinia())
    api.listNotebooks.mockReset().mockResolvedValue([])
    api.createNotebook.mockReset()
    api.getNotebook.mockReset().mockImplementation((id: string) =>
      Promise.resolve(detail({ notebook_id: id })),
    )
    api.updateNotebook.mockReset()
    api.deleteNotebook.mockReset()
    chatApi.streamNotebookChat.mockReset()
    chatApi.loadNotebookMessages.mockReset().mockResolvedValue([])
  })

  it('fetchNotebooks 填充列表并按后端口径排序（置顶优先、最近消息倒序）', async () => {
    api.listNotebooks.mockResolvedValue([
      summary({ notebook_id: 'nb-late', last_message_at: '2026-11-17T12:00:00Z' }),
      summary({ notebook_id: 'nb-pin', is_pinned: true, last_message_at: null }),
      summary({ notebook_id: 'nb-null', last_message_at: null, updated_at: '2026-11-17T10:00:00Z' }),
    ])

    const store = useNotebooksStore()
    await store.fetchNotebooks()

    expect(store.notebooks.map((item) => item.notebook_id)).toEqual([
      'nb-pin',
      'nb-late',
      'nb-null',
    ])
    expect(store.hasNotebooks).toBe(true)
    expect(store.isLoadingList).toBe(false)
    expect(store.errorMessage).toBeNull()
  })

  it('列表加载失败时给出可读文案且不抛异常', async () => {
    api.listNotebooks.mockRejectedValue(new Error('请求失败（HTTP 500）'))

    const store = useNotebooksStore()
    await store.fetchNotebooks()

    expect(store.notebooks).toEqual([])
    expect(store.errorMessage).toBe('请求失败（HTTP 500）')
    expect(store.isLoadingList).toBe(false)
  })

  it('createNotebook 把新笔记本插到最前面并返回摘要，空标题不发请求', async () => {
    api.createNotebook.mockResolvedValue(summary({ notebook_id: 'nb-9', title: '新笔记本' }))

    const store = useNotebooksStore()
    store.notebooks = [summary()]

    await expect(store.createNotebook('   ')).resolves.toBeNull()
    expect(api.createNotebook).not.toHaveBeenCalled()

    await expect(store.createNotebook('  新笔记本  ')).resolves.toMatchObject({
      notebook_id: 'nb-9',
      title: '新笔记本',
    })
    expect(api.createNotebook).toHaveBeenCalledWith('新笔记本')
    expect(store.notebooks.map((notebook) => notebook.notebook_id)).toEqual(['nb-9', 'nb-1'])
  })

  it('openNotebook 一次完成「切当前 + 拉详情 + 拉消息」，并记住单键', async () => {
    chatApi.loadNotebookMessages.mockResolvedValue(HISTORY)

    const store = useNotebooksStore()
    await store.openNotebook('nb-1')

    expect(api.getNotebook).toHaveBeenCalledWith('nb-1')
    expect(chatApi.loadNotebookMessages).toHaveBeenCalledWith('nb-1')
    expect(store.currentNotebookId).toBe('nb-1')
    expect(store.currentNotebook?.title).toBe('操作系统复习')
    expect(store.files).toHaveLength(1)
    expect(store.messages.map((message) => message.content)).toEqual(['问', '答'])
    expect(store.isLoadingHistory).toBe(false)
    expect(localStorage.getItem(ACTIVE_NOTEBOOK_KEY)).toBe('nb-1')
    expect(localStorage.getItem('chat_conversation_id:nb-1')).toBeNull()
  })

  it('切本时先清空旧消息再请求，旧内容不会挂在新标题下面', async () => {
    const store = useNotebooksStore()
    await store.openNotebook('nb-1')
    expect(store.messages).toHaveLength(0)

    chatApi.loadNotebookMessages.mockResolvedValue(HISTORY)
    await store.openNotebook('nb-1')
    expect(store.messages).toHaveLength(2)

    // nb-2 的响应还没回来：调用后同步看到消息已被清空
    let release: (value: unknown) => void = () => {}
    chatApi.loadNotebookMessages.mockImplementation(
      () => new Promise((resolve) => { release = resolve }),
    )
    const pending = store.openNotebook('nb-2')
    expect(store.messages).toEqual([])
    expect(store.currentNotebookId).toBe('nb-2')
    expect(localStorage.getItem(ACTIVE_NOTEBOOK_KEY)).toBe('nb-2')

    release([])
    await pending
    expect(store.messages).toEqual([])
  })

  it('刷新后回到同一本：store 从 notebook_active_id 恢复当前本', async () => {
    localStorage.setItem(ACTIVE_NOTEBOOK_KEY, 'nb-2')
    chatApi.loadNotebookMessages.mockResolvedValue(HISTORY)

    const store = useNotebooksStore()
    expect(store.currentNotebookId).toBe('nb-2')

    await store.openNotebook(store.currentNotebookId as string)
    expect(store.messages).toHaveLength(2)
    // 工作区只留这一个本地键
    const workspaceKeys = Object.keys(localStorage).filter((key) => key.startsWith('notebook'))
    expect(workspaceKeys).toEqual([ACTIVE_NOTEBOOK_KEY])
  })

  it('renameNotebook 同步更新列表卡片与当前详情，PATCH 只带 title', async () => {
    api.updateNotebook.mockResolvedValue(summary({ title: '操作系统（新）' }))

    const store = useNotebooksStore()
    store.notebooks = [summary()]
    await store.openNotebook('nb-1')

    await expect(store.renameNotebook('nb-1', ' 操作系统（新） ')).resolves.toBe(true)

    expect(api.updateNotebook).toHaveBeenCalledWith('nb-1', { title: '操作系统（新）' })
    expect(store.notebooks[0]?.title).toBe('操作系统（新）')
    expect(store.currentNotebook?.title).toBe('操作系统（新）')
    expect(store.currentNotebook?.files).toHaveLength(1)
  })

  it('置顶后置顶项排到最前；取消置顶后回到按最近消息倒序', async () => {
    const store = useNotebooksStore()
    store.notebooks = [
      summary({ notebook_id: 'nb-1', last_message_at: '2026-11-17T10:00:00Z' }),
      summary({ notebook_id: 'nb-2', last_message_at: '2026-11-17T12:00:00Z' }),
    ]

    api.updateNotebook.mockResolvedValue(
      summary({ notebook_id: 'nb-1', is_pinned: true, last_message_at: '2026-11-17T10:00:00Z' }),
    )
    await store.setPinned('nb-1', true)
    expect(store.notebooks.map((item) => item.notebook_id)).toEqual(['nb-1', 'nb-2'])
    expect(store.notebooks[0]?.is_pinned).toBe(true)

    api.updateNotebook.mockResolvedValue(
      summary({ notebook_id: 'nb-1', is_pinned: false, last_message_at: '2026-11-17T10:00:00Z' }),
    )
    await store.setPinned('nb-1', false)
    expect(store.notebooks.map((item) => item.notebook_id)).toEqual(['nb-2', 'nb-1'])
  })

  it('归档只换这一项，不切当前打开的笔记本', async () => {
    api.updateNotebook.mockResolvedValue(summary({ notebook_id: 'nb-1', is_archived: true }))

    const store = useNotebooksStore()
    store.notebooks = [summary()]
    await store.openNotebook('nb-1')

    await expect(store.setArchived('nb-1', true)).resolves.toBe(true)

    expect(api.updateNotebook).toHaveBeenCalledWith('nb-1', { is_archived: true })
    expect(store.notebooks[0]?.is_archived).toBe(true)
    expect(store.currentNotebookId).toBe('nb-1')
  })

  it('404（已被删 / 不是我的）按「已不存在」处理：移出列表并清空当前本', async () => {
    api.updateNotebook.mockRejectedValue(new ApiRequestError('笔记本不存在', 404))

    const store = useNotebooksStore()
    store.notebooks = [summary()]
    await store.openNotebook('nb-1')

    await expect(store.renameNotebook('nb-1', '新标题')).resolves.toBe(false)

    expect(store.errorMessage).toBe('笔记本已不存在')
    expect(store.notebooks).toEqual([])
    expect(store.currentNotebookId).toBeNull()
    expect(localStorage.getItem(ACTIVE_NOTEBOOK_KEY)).toBeNull()
  })

  it('校验失败（422）展示后端给的文案，不是自己编的', async () => {
    api.updateNotebook.mockRejectedValue(new ApiRequestError('笔记本标题不能为空', 422))

    const store = useNotebooksStore()
    store.notebooks = [summary()]

    await expect(store.renameNotebook('nb-1', '新标题')).resolves.toBe(false)

    expect(store.errorMessage).toBe('笔记本标题不能为空')
    expect(store.notebooks).toHaveLength(1)
  })

  it('deleteNotebook 从列表移除；删的是当前本时清空工作区与本地键', async () => {
    api.deleteNotebook.mockResolvedValue(undefined)

    const store = useNotebooksStore()
    store.notebooks = [summary(), summary({ notebook_id: 'nb-2' })]
    await store.openNotebook('nb-1')

    await expect(store.deleteNotebook('nb-1')).resolves.toBe(true)

    expect(store.notebooks.map((notebook) => notebook.notebook_id)).toEqual(['nb-2'])
    expect(store.currentNotebook).toBeNull()
    expect(store.currentNotebookId).toBeNull()
    expect(store.messages).toEqual([])
    expect(localStorage.getItem(ACTIVE_NOTEBOOK_KEY)).toBeNull()
    expect(api.deleteNotebook).toHaveBeenCalledWith('nb-1')
  })

  it('写操作失败时保留原有状态并记录错误', async () => {
    api.deleteNotebook.mockRejectedValue(new Error('删除失败'))

    const store = useNotebooksStore()
    store.notebooks = [summary()]

    await expect(store.deleteNotebook('nb-1')).resolves.toBe(false)

    expect(store.notebooks).toHaveLength(1)
    expect(store.errorMessage).toBe('删除失败')
    expect(store.isSaving).toBe(false)
  })
})
