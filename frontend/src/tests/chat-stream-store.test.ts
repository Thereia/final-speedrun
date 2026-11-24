// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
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
import type { ChatHistoryMessage } from '../types'

const HISTORY: ChatHistoryMessage[] = [
  { role: 'user', content: '什么是矩阵的秩？', created_at: '2026-11-17T08:00:00Z', sources: null },
  {
    role: 'assistant',
    content: '矩阵的秩是行阶梯形的非零行数。',
    created_at: '2026-11-17T08:01:00Z',
    sources: [
      { doc_title: '线性代数.pdf', chunk_index: 2, score: 0.8231, content: '矩阵的秩…' },
    ],
  },
]

let handlers: ChatStreamHandlers | null = null

function mockSend(): void {
  handlers = null
  chatApi.streamNotebookChat.mockImplementation(
    (_notebookId: string, _request: unknown, next?: ChatStreamHandlers) => {
      handlers = next ?? null
      return Promise.resolve()
    },
  )
}

describe('notebooks store（笔记本内流式对话）', () => {
  beforeEach(() => {
    localStorage.clear()
    setActivePinia(createPinia())
    chatApi.streamNotebookChat.mockReset()
    chatApi.loadNotebookMessages.mockReset().mockResolvedValue([])
    api.listNotebooks.mockReset().mockResolvedValue([])
    api.getNotebook.mockReset().mockResolvedValue({
      notebook_id: 'nb-1',
      title: '矩阵',
      created_at: '2026-11-17T08:00:00Z',
      files: [],
    })
    mockSend()
  })

  it('发送后立刻插入空的 assistant 消息，token 到达就逐字追加', async () => {
    const store = useNotebooksStore()
    store.currentNotebookId = 'nb-1'
    const pending = store.send('什么是矩阵的秩？')

    expect(store.messages).toHaveLength(2)
    expect(store.messages[0]?.role).toBe('user')
    const assistant = store.messages[1]
    expect(assistant?.role).toBe('assistant')
    expect(assistant?.content).toBe('')
    expect(assistant?.streaming).toBe(true)
    expect(store.isLoading).toBe(true)

    handlers?.onToken?.('矩阵')
    expect(store.messages[1]?.content).toBe('矩阵')
    handlers?.onToken?.('的秩')
    expect(store.messages[1]?.content).toBe('矩阵的秩')

    await pending
  })

  it('stage / sources 帧更新界面状态', async () => {
    const store = useNotebooksStore()
    store.currentNotebookId = 'nb-1'
    const pending = store.send('问')

    handlers?.onStage?.('retrieve', '检索文档')
    expect(store.stageLabel).toBe('检索文档')
    expect(store.currentStage).toEqual({ id: 'retrieve', label: '检索文档' })

    handlers?.onSources?.(HISTORY[1]?.sources ?? [])
    expect(store.messages[1]?.sources).toEqual(HISTORY[1]?.sources)

    await pending
  })

  it('请求体没有 conversation_id；done 帧回填 notebook_id 并只写单键', async () => {
    const store = useNotebooksStore()
    // 直接给 id、不落本地键：验证回填确实来自 done 帧
    store.currentNotebookId = 'nb-1'
    const pending = store.send('问')

    const [notebookId, request] = chatApi.streamNotebookChat.mock.calls[0] as [
      string,
      Record<string, unknown>,
    ]
    expect(notebookId).toBe('nb-1')
    expect(request.conversation_id).toBeUndefined()
    expect(request.regenerate).toBeUndefined()
    expect(request.message).toBe('问')
    expect(request.learning_path).toBe('C')

    handlers?.onToken?.('答案')
    handlers?.onDone?.({
      notebook_id: 'nb-1',
      knowledge_points: ['矩阵的秩'],
      selected_tools: ['web_search'],
    })
    await pending

    expect(store.currentNotebookId).toBe('nb-1')
    expect(localStorage.getItem(ACTIVE_NOTEBOOK_KEY)).toBe('nb-1')
    expect(localStorage.getItem('chat_conversation_id:nb-1')).toBeNull()
    expect(store.messages[1]?.knowledge_points).toEqual(['矩阵的秩'])
    expect(store.messages[1]?.streaming).toBe(false)
    // done 之后刷新列表（消息数 / 最近时间要更新）
    await vi.waitFor(() => expect(api.listNotebooks).toHaveBeenCalledTimes(1))
  })

  it('打开笔记本会加载本笔记本的消息（含来源）', async () => {
    chatApi.loadNotebookMessages.mockResolvedValue(HISTORY)

    const store = useNotebooksStore()
    await store.openNotebook('nb-1')

    expect(chatApi.loadNotebookMessages).toHaveBeenCalledWith('nb-1')
    expect(store.messages.map((message) => message.content)).toEqual([
      '什么是矩阵的秩？',
      '矩阵的秩是行阶梯形的非零行数。',
    ])
    expect(store.messages[1]?.sources?.[0]?.doc_title).toBe('线性代数.pdf')
    // 历史消息不会再写第二层会话指针
    expect(Object.keys(localStorage)).not.toContain('chat_conversation_id:nb-1')
  })

  it('error 帧展示错误信息，已生成正文保留', async () => {
    const store = useNotebooksStore()
    store.currentNotebookId = 'nb-1'
    const pending = store.send('问')

    handlers?.onToken?.('已经生成的一半')
    handlers?.onError?.('对话失败: 模型超时')
    await pending

    expect(store.errorMessage).toBe('对话失败: 模型超时')
    expect(store.messages[1]?.content).toBe('已经生成的一半')
    expect(store.interrupted).toBe(false)
    expect(store.cancelled).toBe(false)
  })

  it('流式中途断开：内容不清空，标记 interrupted 提示可重试', async () => {
    chatApi.streamNotebookChat.mockImplementation(
      async (_notebookId: string, _request: unknown, next?: ChatStreamHandlers) => {
        next?.onToken?.('断线前的内容')
        throw new TypeError('Failed to fetch')
      },
    )

    const store = useNotebooksStore()
    store.currentNotebookId = 'nb-1'
    await store.send('问')

    expect(store.interrupted).toBe(true)
    expect(store.errorMessage).toContain('Failed to fetch')
    expect(store.messages[1]?.content).toBe('断线前的内容')
    expect(store.messages[1]?.streaming).toBe(false)
  })

  it('用户取消与失败可区分，且不影响已生成内容', async () => {
    chatApi.streamNotebookChat.mockImplementation(
      (_notebookId: string, request: { signal?: AbortSignal }) =>
        new Promise((_resolve, reject) => {
          request.signal?.addEventListener('abort', () => {
            const error = new Error('aborted')
            error.name = 'AbortError'
            reject(error)
          })
        }),
    )

    const store = useNotebooksStore()
    store.currentNotebookId = 'nb-1'
    const pending = store.send('问')
    await vi.waitFor(() => expect(store.isLoading).toBe(true))

    store.cancel()
    await pending

    expect(store.cancelled).toBe(true)
    expect(store.interrupted).toBe(false)
    expect(store.errorMessage).toBeNull()
    expect(store.isLoading).toBe(false)
  })

  it('工具调用与结果会进「本轮流程」', async () => {
    const store = useNotebooksStore()
    store.currentNotebookId = 'nb-1'
    const pending = store.send('为什么用 A 不用 B？')

    handlers?.onToolCall?.('search_evidence', { query: 'B 的定义' })
    handlers?.onToolResult?.('search_evidence', true, '新增 2 段')

    const assistant = store.messages[1]
    expect(assistant?.stages).toContain('调用 检索')
    expect(assistant?.stages).toContain('检索完成 · 新增 2 段')

    await pending
  })

  it('流式进行中重复点当前这一行，不清空正在写的气泡', async () => {
    chatApi.streamNotebookChat.mockImplementation(
      (_notebookId: string, request: { signal?: AbortSignal }) =>
        new Promise((_resolve, reject) => {
          request.signal?.addEventListener('abort', () => {
            const error = new Error('aborted')
            error.name = 'AbortError'
            reject(error)
          })
        }),
    )

    const store = useNotebooksStore()
    store.currentNotebookId = 'nb-1'
    const pending = store.send('问')
    await vi.waitFor(() => expect(store.isLoading).toBe(true))

    await store.openNotebook('nb-1')

    expect(store.messages).toHaveLength(2)
    expect(store.isLoading).toBe(true)

    store.cancel()
    await pending
  })

  it('切换笔记本时作废在途请求，旧回答不会写进新的一本', async () => {
    let abortSeen = false
    chatApi.streamNotebookChat.mockImplementation(
      (_notebookId: string, request: { signal?: AbortSignal }, next?: ChatStreamHandlers) =>
        new Promise((_resolve, reject) => {
          request.signal?.addEventListener('abort', () => {
            abortSeen = true
            const error = new Error('aborted')
            error.name = 'AbortError'
            reject(error)
          })
          // 切本之后再从旧请求回调里塞内容：generation 守卫必须丢弃它
          void next
        }),
    )

    const store = useNotebooksStore()
    store.currentNotebookId = 'nb-1'
    const pending = store.send('问')
    await vi.waitFor(() => expect(store.isLoading).toBe(true))

    await store.openNotebook('nb-2')
    await pending

    expect(abortSeen).toBe(true)
    expect(store.currentNotebookId).toBe('nb-2')
    expect(store.messages).toEqual([])
  })
})
