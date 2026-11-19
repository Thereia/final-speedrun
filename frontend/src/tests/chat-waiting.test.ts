// @vitest-environment jsdom
import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'
import type { ChatStreamHandlers } from '../api/chat'

const api = vi.hoisted(() => ({
  streamNotebookChat: vi.fn(),
  listConversations: vi.fn(),
  loadConversationMessages: vi.fn(),
}))

vi.mock('../api/chat', () => api)

import { useChatStore } from '../stores/chat'
import type { ConversationSummary } from '../types'

const CONVERSATION: ConversationSummary = {
  conversation_id: 'conv-1',
  title: '第一次提问',
  created_at: '2026-11-17T08:00:00Z',
  last_message_at: '2026-11-17T08:01:00Z',
  message_count: 2,
  is_pinned: false,
  is_archived: false,
}

/** 让替身按剧本回调：先发正文，再发 done */
function replyWith(content: string, conversationId: string): void {
  api.streamNotebookChat.mockImplementation(
    async (_notebookId: string, _request: unknown, handlers?: ChatStreamHandlers) => {
      handlers?.onToken?.(content)
      handlers?.onDone?.({
        conversation_id: conversationId,
        knowledge_points: [],
        selected_tools: [],
      })
    },
  )
}

describe('chat store 的等待体验', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    localStorage.clear()
    api.streamNotebookChat.mockReset()
    api.listConversations.mockReset().mockResolvedValue([])
    api.loadConversationMessages.mockReset().mockResolvedValue([])
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('发送后记录开始时间，用户能看到已经等了多久', async () => {
    replyWith('答', 'conv-1')

    const store = useChatStore()
    store.notebookId = 'nb-1'
    await store.send('问')

    expect(store.isLoading).toBe(false)
    expect(store.elapsedSeconds).toBeGreaterThanOrEqual(0)
  })

  it('取消后允许立刻重新发送', async () => {
    api.streamNotebookChat.mockImplementation(
      (_notebookId: string, request: { signal?: AbortSignal }) =>
        new Promise((_resolve, reject) => {
          request.signal?.addEventListener('abort', () => {
            const err = new Error('aborted')
            err.name = 'AbortError'
            reject(err)
          })
        }),
    )

    const store = useChatStore()
    store.notebookId = 'nb-1'
    const pending = store.send('第一次')
    await vi.waitFor(() => expect(store.isLoading).toBe(true))
    store.cancel()
    await pending

    replyWith('第二次的答', 'conv-2')
    await store.send('第二次')

    expect(store.messages[store.messages.length - 1]?.content).toBe('第二次的答')
  })

  it('会话 ID 按笔记本持久化，重新进入时仍能续上同一会话', async () => {
    replyWith('答', 'conv-persist')

    const first = useChatStore()
    first.notebookId = 'nb-1'
    await first.send('问')
    expect(first.activeConversationId).toBe('conv-persist')
    expect(localStorage.getItem('chat_conversation_id:nb-1')).toBe('conv-persist')

    // 模拟刷新：重建 pinia；会话列表里仍有该会话
    setActivePinia(createPinia())
    api.listConversations.mockResolvedValue([
      { ...CONVERSATION, conversation_id: 'conv-persist' },
    ])
    api.loadConversationMessages.mockResolvedValue([
      { role: 'user', content: '问', created_at: '2026-11-17T08:00:00Z', sources: null },
      { role: 'assistant', content: '答', created_at: '2026-11-17T08:01:00Z', sources: null },
    ])

    const second = useChatStore()
    await second.loadForNotebook('nb-1')

    expect(second.activeConversationId).toBe('conv-persist')
    expect(second.messages).toHaveLength(2)
  })

  it('新对话会清掉持久化的会话指针', async () => {
    replyWith('答', 'conv-old')
    const store = useChatStore()
    store.notebookId = 'nb-1'
    await store.send('问')

    store.startNewConversation()

    expect(store.activeConversationId).toBeNull()
    expect(localStorage.getItem('chat_conversation_id:nb-1')).toBeNull()
  })
})
