// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

const api = vi.hoisted(() => ({
  streamNotebookChat: vi.fn(),
  listConversations: vi.fn(),
  loadConversationMessages: vi.fn(),
  updateConversation: vi.fn(),
  deleteConversation: vi.fn(),
}))

vi.mock('../api/chat', () => api)

import { useChatStore } from '../stores/chat'
import { ApiRequestError } from '../api/index'
import type { ConversationSummary } from '../types'

function conversation(patch: Partial<ConversationSummary> & { conversation_id: string }) {
  return {
    title: '会话',
    created_at: '2026-11-17T08:00:00Z',
    last_message_at: '2026-11-17T08:05:00Z',
    message_count: 2,
    is_pinned: false,
    is_archived: false,
    ...patch,
  } as ConversationSummary
}

const HISTORY = [
  { role: 'user' as const, content: '问', created_at: '2026-11-17T08:00:00Z', sources: null },
  { role: 'assistant' as const, content: '答', created_at: '2026-11-17T08:01:00Z', sources: null },
]

describe('会话管理（重命名 / 置顶 / 删除）', () => {
  beforeEach(() => {
    localStorage.clear()
    setActivePinia(createPinia())
    api.streamNotebookChat.mockReset()
    api.listConversations.mockReset().mockResolvedValue([])
    api.loadConversationMessages.mockReset().mockResolvedValue([])
    api.updateConversation.mockReset()
    api.deleteConversation.mockReset()
  })

  it('重命名成功后本地列表项立刻换标题', async () => {
    api.listConversations.mockResolvedValue([conversation({ conversation_id: 'c-1', title: '旧标题' })])
    api.loadConversationMessages.mockResolvedValue(HISTORY)
    api.updateConversation.mockResolvedValue(
      conversation({ conversation_id: 'c-1', title: '新标题' }),
    )

    const store = useChatStore()
    await store.loadForNotebook('nb-1')

    await expect(store.renameConversation('c-1', '新标题')).resolves.toBe(true)

    expect(api.updateConversation).toHaveBeenCalledWith('nb-1', 'c-1', { title: '新标题' })
    expect(store.conversations[0]?.title).toBe('新标题')
    expect(store.errorMessage).toBeNull()
  })

  it('置顶后置顶项排到最前；取消置顶后回到按最近消息倒序', async () => {
    api.listConversations.mockResolvedValue([
      conversation({
        conversation_id: 'c-1',
        last_message_at: '2026-11-17T10:00:00Z',
      }),
      conversation({
        conversation_id: 'c-2',
        last_message_at: '2026-11-17T12:00:00Z',
      }),
    ])

    const store = useChatStore()
    await store.loadForNotebook('nb-1')
    // 加载时信任后端给好的顺序
    expect(store.conversations.map((item) => item.conversation_id)).toEqual(['c-1', 'c-2'])

    api.updateConversation.mockResolvedValue(
      conversation({ conversation_id: 'c-1', is_pinned: true, last_message_at: '2026-11-17T10:00:00Z' }),
    )
    await store.pinConversation('c-1', true)
    expect(store.conversations.map((item) => item.conversation_id)).toEqual(['c-1', 'c-2'])
    expect(store.conversations[0]?.is_pinned).toBe(true)

    api.updateConversation.mockResolvedValue(
      conversation({ conversation_id: 'c-1', is_pinned: false, last_message_at: '2026-11-17T10:00:00Z' }),
    )
    await store.pinConversation('c-1', false)
    // 取消置顶后按 last_message_at 倒序：c-2 更新，排前面
    expect(store.conversations.map((item) => item.conversation_id)).toEqual(['c-2', 'c-1'])
  })

  it('没有最近消息的会话排在最后（NULLS LAST）', async () => {
    api.listConversations.mockResolvedValue([
      conversation({ conversation_id: 'c-1', last_message_at: null }),
      conversation({ conversation_id: 'c-2', last_message_at: '2026-11-17T12:00:00Z' }),
    ])

    const store = useChatStore()
    await store.loadForNotebook('nb-1')

    // 用置顶再取消触发一次本地重排
    api.updateConversation.mockResolvedValue(
      conversation({ conversation_id: 'c-2', is_pinned: true, last_message_at: '2026-11-17T12:00:00Z' }),
    )
    await store.pinConversation('c-2', true)
    api.updateConversation.mockResolvedValue(
      conversation({ conversation_id: 'c-2', is_pinned: false, last_message_at: '2026-11-17T12:00:00Z' }),
    )
    await store.pinConversation('c-2', false)

    expect(store.conversations.map((item) => item.conversation_id)).toEqual(['c-2', 'c-1'])
  })

  it('删除成功后从列表移除；删的是当前会话时清空消息与指针', async () => {
    api.listConversations.mockResolvedValue([
      conversation({ conversation_id: 'c-1' }),
      conversation({ conversation_id: 'c-2' }),
    ])
    api.loadConversationMessages.mockResolvedValue(HISTORY)
    api.deleteConversation.mockResolvedValue(undefined)

    const store = useChatStore()
    await store.loadForNotebook('nb-1')
    await store.selectConversation('c-1')
    expect(store.messages).toHaveLength(2)

    await expect(store.removeConversation('c-1')).resolves.toBe(true)

    expect(api.deleteConversation).toHaveBeenCalledWith('nb-1', 'c-1')
    expect(store.conversations.map((item) => item.conversation_id)).toEqual(['c-2'])
    expect(store.activeConversationId).toBeNull()
    expect(store.messages).toEqual([])
    expect(localStorage.getItem('chat_conversation_id:nb-1')).toBeNull()
  })

  it('二次删除（404）提示「会话已不存在」并从列表移除，不整页报错', async () => {
    api.listConversations.mockResolvedValue([conversation({ conversation_id: 'c-1' })])
    api.loadConversationMessages.mockResolvedValue(HISTORY)
    api.deleteConversation.mockRejectedValue(new ApiRequestError('会话不存在', 404))

    const store = useChatStore()
    await store.loadForNotebook('nb-1')

    await expect(store.removeConversation('c-1')).resolves.toBe(false)

    expect(store.errorMessage).toBe('会话已不存在')
    expect(store.conversations).toEqual([])
  })

  it('重命名撞上 404（会话已被删）同样按「已不存在」处理', async () => {
    api.listConversations.mockResolvedValue([conversation({ conversation_id: 'c-1' })])
    api.loadConversationMessages.mockResolvedValue(HISTORY)
    api.updateConversation.mockRejectedValue(new ApiRequestError('会话不存在', 404))

    const store = useChatStore()
    await store.loadForNotebook('nb-1')
    await store.selectConversation('c-1')

    await expect(store.renameConversation('c-1', '新标题')).resolves.toBe(false)

    expect(store.errorMessage).toBe('会话已不存在')
    expect(store.conversations).toEqual([])
    expect(store.activeConversationId).toBeNull()
  })

  it('校验失败（422）展示后端给的文案，不是自己编的', async () => {
    api.listConversations.mockResolvedValue([conversation({ conversation_id: 'c-1' })])
    api.updateConversation.mockRejectedValue(new ApiRequestError('会话标题不能为空', 422))

    const store = useChatStore()
    await store.loadForNotebook('nb-1')

    await expect(store.renameConversation('c-1', '   ')).resolves.toBe(false)

    expect(store.errorMessage).toBe('会话标题不能为空')
    expect(store.conversations).toHaveLength(1)
  })
})
