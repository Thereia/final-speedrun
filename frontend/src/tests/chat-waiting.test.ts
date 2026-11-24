// @vitest-environment jsdom
import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'
import type { ChatStreamHandlers } from '../api/chat'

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

/** 让替身按剧本回调：先发正文，再发 done */
function replyWith(content: string): void {
  chatApi.streamNotebookChat.mockImplementation(
    async (_notebookId: string, _request: unknown, handlers?: ChatStreamHandlers) => {
      handlers?.onToken?.(content)
      handlers?.onDone?.({
        notebook_id: 'nb-1',
        knowledge_points: [],
        selected_tools: [],
      })
    },
  )
}

describe('对话的等待体验', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    localStorage.clear()
    chatApi.streamNotebookChat.mockReset()
    chatApi.loadNotebookMessages.mockReset().mockResolvedValue([])
    api.listNotebooks.mockReset().mockResolvedValue([])
    api.getNotebook.mockReset()
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('发送后记录开始时间，用户能看到已经等了多久', async () => {
    replyWith('答')

    const store = useNotebooksStore()
    store.currentNotebookId = 'nb-1'
    await store.send('问')

    expect(store.isLoading).toBe(false)
    expect(store.elapsedSeconds).toBeGreaterThanOrEqual(0)
  })

  it('取消后允许立刻重新发送', async () => {
    chatApi.streamNotebookChat.mockImplementation(
      (_notebookId: string, request: { signal?: AbortSignal }) =>
        new Promise((_resolve, reject) => {
          request.signal?.addEventListener('abort', () => {
            const err = new Error('aborted')
            err.name = 'AbortError'
            reject(err)
          })
        }),
    )

    const store = useNotebooksStore()
    store.currentNotebookId = 'nb-1'
    const pending = store.send('第一次')
    await vi.waitFor(() => expect(store.isLoading).toBe(true))
    store.cancel()
    await pending

    replyWith('第二次的答')
    await store.send('第二次')

    expect(store.messages[store.messages.length - 1]?.content).toBe('第二次的答')
  })

  it('刷新后回到同一本：本地只记 notebook_active_id，消息按本重新拉', async () => {
    localStorage.setItem(ACTIVE_NOTEBOOK_KEY, 'nb-1')
    api.getNotebook.mockResolvedValue({
      notebook_id: 'nb-1',
      title: '矩阵',
      created_at: '2026-11-17T08:00:00Z',
      files: [],
    })
    chatApi.loadNotebookMessages.mockResolvedValue([
      { role: 'user', content: '问', created_at: '2026-11-17T08:00:00Z', sources: null },
      { role: 'assistant', content: '答', created_at: '2026-11-17T08:01:00Z', sources: null },
    ])

    const store = useNotebooksStore()
    expect(store.currentNotebookId).toBe('nb-1')

    await store.openNotebook('nb-1')

    expect(store.messages).toHaveLength(2)
    expect(localStorage.getItem(ACTIVE_NOTEBOOK_KEY)).toBe('nb-1')
    // 没有第二层对话键
    expect(Object.keys(localStorage).filter((key) => key.startsWith('chat_'))).toEqual([])
  })

  it('清空工作区（登出）会删掉本地单键', async () => {
    const store = useNotebooksStore()
    store.currentNotebookId = 'nb-1'
    localStorage.setItem(ACTIVE_NOTEBOOK_KEY, 'nb-1')

    store.clearCurrent()

    expect(store.currentNotebookId).toBeNull()
    expect(store.messages).toEqual([])
    expect(localStorage.getItem(ACTIVE_NOTEBOOK_KEY)).toBeNull()
  })
})
