// @vitest-environment jsdom
import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'
import type { ChatStreamHandlers } from '../api/chatStream'

vi.mock('../api/chatStream', () => ({
  streamChat: vi.fn(),
}))

import { streamChat } from '../api/chatStream'
import { useChatStore } from '../stores/chat'

const mockedStream = vi.mocked(streamChat)

/** 让替身按剧本回调：先发正文，再发 done */
function replyWith(content: string, sessionId: string): void {
  mockedStream.mockImplementation(async (_req, handlers?: ChatStreamHandlers) => {
    handlers?.onToken?.(content)
    handlers?.onDone?.({
      session_id: sessionId,
      knowledge_points: [],
      selected_tools: [],
    })
  })
}

describe('chat store 的等待体验', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    localStorage.clear()
    mockedStream.mockReset()
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('发送后记录开始时间，用户能看到已经等了多久', async () => {
    replyWith('答', 's1')

    const store = useChatStore()
    await store.send('问')

    expect(store.isLoading).toBe(false)
    expect(store.elapsedSeconds).toBeGreaterThanOrEqual(0)
  })

  it('用户可以取消在途请求，且能区分「我取消的」与「真失败」', async () => {
    // 模拟一个永不返回、但会响应 abort 的流
    mockedStream.mockImplementation(
      (req) =>
        new Promise((_resolve, reject) => {
          req.signal?.addEventListener('abort', () => {
            const err = new Error('aborted')
            err.name = 'AbortError'
            reject(err)
          })
        }),
    )

    const store = useChatStore()
    const pending = store.send('问')
    await vi.waitFor(() => expect(store.isLoading).toBe(true))

    store.cancel()
    await pending

    expect(store.isLoading).toBe(false)
    expect(store.cancelled).toBe(true)
    expect(store.errorMessage).toBeNull()
    expect(store.interrupted).toBe(false)
  })

  it('取消后允许立刻重新发送', async () => {
    mockedStream.mockImplementation(
      (req) =>
        new Promise((_resolve, reject) => {
          req.signal?.addEventListener('abort', () => {
            const err = new Error('aborted')
            err.name = 'AbortError'
            reject(err)
          })
        }),
    )

    const store = useChatStore()
    const pending = store.send('第一次')
    await vi.waitFor(() => expect(store.isLoading).toBe(true))
    store.cancel()
    await pending

    replyWith('第二次的答', 's2')
    await store.send('第二次')

    expect(store.messages[store.messages.length - 1]?.content).toBe('第二次的答')
  })

  it('sessionId 持久化，刷新页面后仍能续上同一会话', async () => {
    replyWith('答', 'persist-me')

    const first = useChatStore()
    await first.send('问')
    expect(first.sessionId).toBe('persist-me')

    // 模拟刷新：重建 pinia
    setActivePinia(createPinia())
    const second = useChatStore()

    expect(second.sessionId).toBe('persist-me')
  })

  it('新对话会清掉持久化的会话', async () => {
    replyWith('答', 'old')
    const store = useChatStore()
    await store.send('问')

    store.reset()

    expect(store.sessionId).toBeNull()
    expect(localStorage.getItem('chat_session_id')).toBeNull()
  })
})
