// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import type { ChatStreamHandlers } from '../api/chat'

const api = vi.hoisted(() => ({
  streamNotebookChat: vi.fn(),
  listConversations: vi.fn(),
  loadConversationMessages: vi.fn(),
}))

vi.mock('../api/chat', () => api)

import { useChatStore } from '../stores/chat'
import type { ChatHistoryMessage, ConversationSummary } from '../types'

const CONVERSATION: ConversationSummary = {
  conversation_id: 'conv-1',
  title: '矩阵的秩',
  created_at: '2026-11-17T08:00:00Z',
  last_message_at: '2026-11-17T08:05:00Z',
  message_count: 2,
  is_pinned: false,
  is_archived: false,
}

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
  api.streamNotebookChat.mockImplementation(
    (_notebookId: string, _request: unknown, next?: ChatStreamHandlers) => {
      handlers = next ?? null
      return Promise.resolve()
    },
  )
}

describe('chat store（笔记本内流式对话）', () => {
  beforeEach(() => {
    localStorage.clear()
    setActivePinia(createPinia())
    api.streamNotebookChat.mockReset()
    api.listConversations.mockReset().mockResolvedValue([])
    api.loadConversationMessages.mockReset().mockResolvedValue([])
    mockSend()
  })

  it('发送后立刻插入空的 assistant 消息，token 到达就逐字追加', async () => {
    const store = useChatStore()
    store.notebookId = 'nb-1'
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
    const store = useChatStore()
    store.notebookId = 'nb-1'
    const pending = store.send('问')

    handlers?.onStage?.('retrieve', '检索文档')
    expect(store.stageLabel).toBe('检索文档')
    expect(store.currentStage).toEqual({ id: 'retrieve', label: '检索文档' })

    handlers?.onSources?.(HISTORY[1]?.sources ?? [])
    expect(store.messages[1]?.sources).toEqual(HISTORY[1]?.sources)

    await pending
  })

  it('新会话发送不带 conversation_id；done 写入 conversation_id 并持久化', async () => {
    const store = useChatStore()
    store.notebookId = 'nb-1'
    const pending = store.send('问')

    const [, request] = api.streamNotebookChat.mock.calls[0] as [string, Record<string, unknown>]
    expect(request.conversation_id).toBeUndefined()

    handlers?.onToken?.('答案')
    handlers?.onDone?.({
      conversation_id: 'conv-9',
      knowledge_points: ['矩阵的秩'],
      selected_tools: ['web_search'],
    })
    await pending

    expect(store.activeConversationId).toBe('conv-9')
    expect(localStorage.getItem('chat_conversation_id:nb-1')).toBe('conv-9')
    expect(store.messages[1]?.knowledge_points).toEqual(['矩阵的秩'])
    expect(store.messages[1]?.streaming).toBe(false)
    // done 之后刷新会话列表（新会话需要出现在左栏）
    await vi.waitFor(() => expect(api.listConversations).toHaveBeenCalledTimes(1))
  })

  it('已有选中会话时，发送带上 conversation_id 以续上下文', async () => {
    api.listConversations.mockResolvedValue([CONVERSATION])
    api.loadConversationMessages.mockResolvedValue(HISTORY)

    const store = useChatStore()
    await store.loadForNotebook('nb-1')
    await store.selectConversation('conv-1')

    const pending = store.send('追问')
    const [, request] = api.streamNotebookChat.mock.calls[0] as [string, Record<string, unknown>]
    expect(request.conversation_id).toBe('conv-1')

    await pending
  })

  it('点历史会话加载该会话消息（含来源）', async () => {
    api.listConversations.mockResolvedValue([CONVERSATION])
    api.loadConversationMessages.mockResolvedValue(HISTORY)

    const store = useChatStore()
    await store.loadForNotebook('nb-1')
    await store.selectConversation('conv-1')

    expect(api.loadConversationMessages).toHaveBeenCalledWith('nb-1', 'conv-1')
    expect(store.activeConversationId).toBe('conv-1')
    expect(store.messages.map((message) => message.content)).toEqual([
      '什么是矩阵的秩？',
      '矩阵的秩是行阶梯形的非零行数。',
    ])
    expect(store.messages[1]?.sources?.[0]?.doc_title).toBe('线性代数.pdf')
    expect(localStorage.getItem('chat_conversation_id:nb-1')).toBe('conv-1')
  })

  it('刷新后恢复：loadForNotebook 拉列表并加载上次会话的消息', async () => {
    localStorage.setItem('chat_conversation_id:nb-1', 'conv-1')
    api.listConversations.mockResolvedValue([CONVERSATION])
    api.loadConversationMessages.mockResolvedValue(HISTORY)

    const store = useChatStore()
    await store.loadForNotebook('nb-1')

    expect(store.notebookId).toBe('nb-1')
    expect(store.activeConversationId).toBe('conv-1')
    expect(store.messages).toHaveLength(2)
    expect(store.messages[0]?.content).toBe('什么是矩阵的秩？')
  })

  it('本地记录的会话已被删除时，清掉指针而不是反复请求', async () => {
    localStorage.setItem('chat_conversation_id:nb-1', 'conv-gone')
    api.listConversations.mockResolvedValue([CONVERSATION])

    const store = useChatStore()
    await store.loadForNotebook('nb-1')

    expect(store.activeConversationId).toBeNull()
    expect(localStorage.getItem('chat_conversation_id:nb-1')).toBeNull()
    expect(api.loadConversationMessages).not.toHaveBeenCalled()
  })

  it('切换笔记本会清空上一个笔记本的消息与会话', async () => {
    localStorage.setItem('chat_conversation_id:nb-1', 'conv-1')
    api.listConversations.mockResolvedValue([CONVERSATION])
    api.loadConversationMessages.mockResolvedValue(HISTORY)

    const store = useChatStore()
    await store.loadForNotebook('nb-1')
    expect(store.messages).toHaveLength(2)

    api.listConversations.mockResolvedValue([])
    await store.loadForNotebook('nb-2')

    expect(store.notebookId).toBe('nb-2')
    expect(store.messages).toEqual([])
    expect(store.activeConversationId).toBeNull()
  })

  it('新对话清空消息与本地会话指针，但保留会话列表', async () => {
    api.listConversations.mockResolvedValue([CONVERSATION])
    api.loadConversationMessages.mockResolvedValue(HISTORY)

    const store = useChatStore()
    await store.loadForNotebook('nb-1')

    store.startNewConversation()

    expect(store.messages).toEqual([])
    expect(store.activeConversationId).toBeNull()
    expect(localStorage.getItem('chat_conversation_id:nb-1')).toBeNull()
    expect(store.conversations).toHaveLength(1)
  })

  it('error 帧展示错误信息，已生成正文保留', async () => {
    const store = useChatStore()
    store.notebookId = 'nb-1'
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
    api.streamNotebookChat.mockImplementation(
      async (_notebookId: string, _request: unknown, next?: ChatStreamHandlers) => {
        next?.onToken?.('断线前的内容')
        throw new TypeError('Failed to fetch')
      },
    )

    const store = useChatStore()
    store.notebookId = 'nb-1'
    await store.send('问')

    expect(store.interrupted).toBe(true)
    expect(store.errorMessage).toContain('Failed to fetch')
    expect(store.messages[1]?.content).toBe('断线前的内容')
    expect(store.messages[1]?.streaming).toBe(false)
  })

  it('用户取消与失败可区分，且不影响已生成内容', async () => {
    api.streamNotebookChat.mockImplementation(
      (_notebookId: string, request: { signal?: AbortSignal }) =>
        new Promise((_resolve, reject) => {
          request.signal?.addEventListener('abort', () => {
            const error = new Error('aborted')
            error.name = 'AbortError'
            reject(error)
          })
        }),
    )

    const store = useChatStore()
    store.notebookId = 'nb-1'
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
    const store = useChatStore()
    store.notebookId = 'nb-1'
    const pending = store.send('为什么用 A 不用 B？')

    handlers?.onToolCall?.('search_evidence', { query: 'B 的定义' })
    handlers?.onToolResult?.('search_evidence', true, '新增 2 段')

    const assistant = store.messages[1]
    expect(assistant?.stages).toContain('调用 检索')
    expect(assistant?.stages).toContain('检索完成 · 新增 2 段')

    await pending
  })
})
