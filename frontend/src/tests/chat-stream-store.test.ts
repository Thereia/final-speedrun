// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import type { ChatStreamHandlers } from '../api/chatStream'

/**
 * 用可控的 streamChat 替身驱动 store：
 * 测试拿到 handlers 后自己决定什么时候发 stage / sources / token / done / error。
 */
const streamMock = vi.hoisted(() => vi.fn())
vi.mock('../api/chatStream', () => ({ streamChat: streamMock }))

import { useChatStore } from '../stores/chat'

const SOURCES = [
  { doc_title: '线性代数.pdf', chunk_index: 2, score: 0.8231, content: '矩阵的秩等于行阶梯形的非零行数。' },
]

let handlers: ChatStreamHandlers | null = null

function mockStream(): void {
  handlers = null
  streamMock.mockImplementation(
    (_request: unknown, next?: ChatStreamHandlers): Promise<void> => {
      handlers = next ?? null
      return Promise.resolve()
    },
  )
}

describe('chat store 的流式渲染', () => {
  beforeEach(() => {
    localStorage.clear()
    setActivePinia(createPinia())
    streamMock.mockReset()
    mockStream()
  })

  it('发送后立刻插入空的 assistant 消息，token 到达就逐字追加', async () => {
    const store = useChatStore()
    const pending = store.send('什么是矩阵的秩？')

    // 还没收到任何 token：两条消息已在列表里，assistant 是空白且处于 streaming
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

  it('stage 帧更新当前阶段（label 给用户看，id 给程序判断）', async () => {
    const store = useChatStore()
    const pending = store.send('问')

    handlers?.onStage?.('retrieve', '检索文档')
    expect(store.stageLabel).toBe('检索文档')
    expect(store.currentStage).toEqual({ id: 'retrieve', label: '检索文档' })

    handlers?.onStage?.('compose', '组织回答')
    expect(store.stageLabel).toBe('组织回答')

    await pending
  })

  it('sources 帧挂到 assistant 消息上', async () => {
    const store = useChatStore()
    const pending = store.send('问')

    handlers?.onSources?.(SOURCES)

    expect(store.messages[1]?.sources).toEqual(SOURCES)
    await pending
  })

  it('done 帧写入 session_id（持久化）与 knowledge_points', async () => {
    const store = useChatStore()
    const pending = store.send('问')

    handlers?.onToken?.('答案正文')
    handlers?.onDone?.({
      session_id: 'sess-stream-1',
      knowledge_points: ['矩阵的秩'],
      selected_tools: ['web_search'],
    })
    await pending

    expect(store.sessionId).toBe('sess-stream-1')
    expect(localStorage.getItem('chat_session_id')).toBe('sess-stream-1')
    expect(store.messages[1]?.knowledge_points).toEqual(['矩阵的秩'])
    expect(store.messages[1]?.selected_tools).toEqual(['web_search'])
    expect(store.messages[1]?.content).toBe('答案正文')
    expect(store.messages[1]?.streaming).toBe(false)
    expect(store.isLoading).toBe(false)
    expect(store.stageLabel).toBeNull()
    expect(store.errorMessage).toBeNull()
  })

  it('error 帧展示错误信息，已生成的正文保留', async () => {
    const store = useChatStore()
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
    streamMock.mockImplementation(async (_request: unknown, next?: ChatStreamHandlers) => {
      next?.onToken?.('断线前的内容')
      throw new TypeError('Failed to fetch')
    })

    const store = useChatStore()
    await store.send('问')

    expect(store.interrupted).toBe(true)
    expect(store.errorMessage).toContain('Failed to fetch')
    expect(store.messages[1]?.content).toBe('断线前的内容')
    expect(store.messages[1]?.streaming).toBe(false)
    expect(store.isLoading).toBe(false)
  })

  it('流正常关闭但没有 done 帧，也按中断处理', async () => {
    streamMock.mockImplementation(async (_request: unknown, next?: ChatStreamHandlers) => {
      next?.onToken?.('看起来写了一半')
    })

    const store = useChatStore()
    await store.send('问')

    expect(store.interrupted).toBe(true)
    expect(store.errorMessage).toContain('连接中断')
    expect(store.messages[1]?.content).toBe('看起来写了一半')
  })

  it('一个字都没收到就结束时，去掉空气泡不留垃圾消息', async () => {
    const store = useChatStore()
    await store.send('问')

    expect(store.messages).toHaveLength(1)
    expect(store.messages[0]?.role).toBe('user')
  })
})
