// @vitest-environment jsdom
import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'
import { useChatStore } from '../stores/chat'

vi.mock('../api/chat', () => ({
  sendMessage: vi.fn(),
}))

import { sendMessage } from '../api/chat'

const mockedSend = vi.mocked(sendMessage)

describe('chat store 的等待体验', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    localStorage.clear()
    mockedSend.mockReset()
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('发送后记录开始时间，用户能看到已经等了多久', async () => {
    mockedSend.mockResolvedValue({
      session_id: 's1',
      response: '答',
      knowledge_points: [],
      selected_tools: [],
    })

    const store = useChatStore()
    await store.send('问')

    expect(store.isLoading).toBe(false)
    expect(store.elapsedSeconds).toBeGreaterThanOrEqual(0)
  })

  it('用户可以取消在途请求，且能区分「我取消的」与「真失败」', async () => {
    // 模拟一个永不返回、但会响应 abort 的请求
    mockedSend.mockImplementation(
      (req) =>
        new Promise((_resolve, reject) => {
          req.signal?.addEventListener('abort', () => {
            const err = new Error('aborted')
            err.name = 'CanceledError'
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
  })

  it('取消后允许立刻重新发送', async () => {
    mockedSend.mockImplementation(
      (req) =>
        new Promise((_resolve, reject) => {
          req.signal?.addEventListener('abort', () => {
            const err = new Error('aborted')
            err.name = 'CanceledError'
            reject(err)
          })
        }),
    )

    const store = useChatStore()
    const pending = store.send('第一次')
    await vi.waitFor(() => expect(store.isLoading).toBe(true))
    store.cancel()
    await pending

    mockedSend.mockResolvedValue({
      session_id: 's2',
      response: '第二次的答',
      knowledge_points: [],
      selected_tools: [],
    })
    await store.send('第二次')

    expect(store.messages[store.messages.length - 1]?.content).toBe('第二次的答')
  })

  it('sessionId 持久化，刷新页面后仍能续上同一会话', async () => {
    mockedSend.mockResolvedValue({
      session_id: 'persist-me',
      response: '答',
      knowledge_points: [],
      selected_tools: [],
    })

    const first = useChatStore()
    await first.send('问')
    expect(first.sessionId).toBe('persist-me')

    // 模拟刷新：重建 pinia
    setActivePinia(createPinia())
    const second = useChatStore()

    expect(second.sessionId).toBe('persist-me')
  })

  it('新对话会清掉持久化的会话', async () => {
    mockedSend.mockResolvedValue({
      session_id: 'old',
      response: '答',
      knowledge_points: [],
      selected_tools: [],
    })
    const store = useChatStore()
    await store.send('问')

    store.reset()

    expect(store.sessionId).toBeNull()
    expect(localStorage.getItem('chat_session_id')).toBeNull()
  })
})
