// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia, type Pinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import { nextTick } from 'vue'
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

import { useNotebooksStore } from '../stores/notebooks'
import MessageList from '../components/ChatBox/MessageList.vue'
import type { Message } from '../types'

const OLD_SOURCES = [
  { doc_title: '数据库系统原理.docx', chunk_index: 0, score: 0.5, content: '原文' },
]

const USER_MESSAGE: Message = {
  id: 'm-user',
  role: 'user',
  content: '2PL 能避免死锁吗？',
  timestamp: '2026-11-18T09:00:00Z',
}

const OLD_ANSWER: Message = {
  id: 'm-answer',
  role: 'assistant',
  content: '旧回答：不能。',
  timestamp: '2026-11-18T09:00:42Z',
  knowledge_points: ['旧知识点'],
  selected_tools: ['旧工具'],
  sources: OLD_SOURCES,
  stages: ['检索文档', '组织回答'],
}

let handlers: ChatStreamHandlers | null = null

/** 让替身卡住直到 abort：用来测取消路径 */
function mockStall(): void {
  chatApi.streamNotebookChat.mockImplementation(
    (_notebookId: string, request: { signal?: AbortSignal }, next?: ChatStreamHandlers) =>
      new Promise((_resolve, reject) => {
        handlers = next ?? null
        request.signal?.addEventListener('abort', () => {
          const error = new Error('aborted')
          error.name = 'AbortError'
          reject(error)
        })
      }),
  )
}

describe('重新生成上一条回答', () => {
  let pinia: Pinia

  beforeEach(() => {
    localStorage.clear()
    pinia = createPinia()
    setActivePinia(pinia)
    handlers = null
    chatApi.streamNotebookChat.mockReset()
    chatApi.loadNotebookMessages.mockReset().mockResolvedValue([])
    api.listNotebooks.mockReset().mockResolvedValue([])

    const store = useNotebooksStore()
    store.currentNotebookId = 'nb-1'
    store.messages = [USER_MESSAGE, OLD_ANSWER]
  })

  it('不新增用户气泡：请求带 regenerate 与那条提问，原气泡清空重跑', async () => {
    chatApi.streamNotebookChat.mockImplementation(
      async (_notebookId: string, _request: unknown, next?: ChatStreamHandlers) => {
        handlers = next ?? null
      },
    )
    const store = useNotebooksStore()

    const pending = store.regenerate()

    const [notebookId, request] = chatApi.streamNotebookChat.mock.calls[0] as [
      string,
      Record<string, unknown>,
    ]
    expect(notebookId).toBe('nb-1')
    expect(request).toMatchObject({
      message: '2PL 能避免死锁吗？',
      regenerate: true,
      learning_path: 'C',
    })
    // 单 id 契约：请求体里没有 conversation_id
    expect(request.conversation_id).toBeUndefined()
    // 消息条数不变：既不新增用户气泡，也不新增助手气泡
    expect(store.messages).toHaveLength(2)
    expect(store.messages[0]?.content).toBe('2PL 能避免死锁吗？')
    expect(store.messages[1]?.content).toBe('')
    expect(store.messages[1]?.streaming).toBe(true)
    expect(store.messages[1]?.knowledge_points).toBeUndefined()

    await pending
  })

  it('token 帧写进同一条气泡，done 帧更新知识点与工具', async () => {
    chatApi.streamNotebookChat.mockImplementation(
      async (_notebookId: string, _request: unknown, next?: ChatStreamHandlers) => {
        handlers = next ?? null
      },
    )
    const store = useNotebooksStore()
    const pending = store.regenerate()

    handlers?.onToken?.('新回答：')
    handlers?.onToken?.('严格 2PL 也不能。')
    expect(store.messages[1]?.content).toBe('新回答：严格 2PL 也不能。')

    handlers?.onDone?.({
      notebook_id: 'nb-1',
      knowledge_points: ['新知识点'],
      selected_tools: ['新工具'],
    })
    await pending

    expect(store.messages[1]?.content).toBe('新回答：严格 2PL 也不能。')
    expect(store.messages[1]?.knowledge_points).toEqual(['新知识点'])
    expect(store.messages[1]?.selected_tools).toEqual(['新工具'])
    expect(store.messages[1]?.streaming).toBe(false)
  })

  it('取消后旧回答完整恢复（正文 + 知识点 + 工具 + 来源 + 阶段）', async () => {
    mockStall()
    const store = useNotebooksStore()
    const pending = store.regenerate()
    await vi.waitFor(() => expect(store.isLoading).toBe(true))

    handlers?.onToken?.('半截新回答')
    store.cancel()
    await pending

    const restored = store.messages[1]
    expect(restored?.content).toBe('旧回答：不能。')
    expect(restored?.knowledge_points).toEqual(['旧知识点'])
    expect(restored?.selected_tools).toEqual(['旧工具'])
    expect(restored?.sources).toEqual(OLD_SOURCES)
    expect(restored?.stages).toEqual(['检索文档', '组织回答'])
    expect(restored?.streaming).toBe(false)
    expect(store.cancelled).toBe(true)
    expect(store.isLoading).toBe(false)
  })

  it('失败时同样恢复旧回答，并保留失败提示', async () => {
    chatApi.streamNotebookChat.mockImplementation(
      async (_notebookId: string, _request: unknown, next?: ChatStreamHandlers) => {
        handlers = next ?? null
      },
    )
    const store = useNotebooksStore()
    const pending = store.regenerate()

    handlers?.onToken?.('半截新回答')
    handlers?.onError?.('对话失败: 模型超时')
    await pending

    expect(store.messages[1]?.content).toBe('旧回答：不能。')
    expect(store.messages[1]?.knowledge_points).toEqual(['旧知识点'])
    expect(store.messages[1]?.streaming).toBe(false)
    expect(store.errorMessage).toBe('对话失败: 模型超时')
  })

  it('没有打开的笔记本时不发请求', async () => {
    const store = useNotebooksStore()
    store.currentNotebookId = null

    await store.regenerate()

    expect(chatApi.streamNotebookChat).not.toHaveBeenCalled()
    expect(store.messages[1]?.content).toBe('旧回答：不能。')
  })

  it('最后一条不是助手消息时不发请求', async () => {
    const store = useNotebooksStore()
    store.messages = [USER_MESSAGE]

    await store.regenerate()

    expect(chatApi.streamNotebookChat).not.toHaveBeenCalled()
  })
})

describe('「重新生成」按钮的出现时机', () => {
  beforeEach(() => {
    localStorage.clear()
    setActivePinia(createPinia())
    chatApi.streamNotebookChat.mockReset()
    chatApi.loadNotebookMessages.mockReset().mockResolvedValue([])
    api.listNotebooks.mockReset().mockResolvedValue([])
  })

  function seed(patch: { open?: boolean; loading?: boolean } = {}) {
    const store = useNotebooksStore()
    store.currentNotebookId = (patch.open ?? true) ? 'nb-1' : null
    store.isLoading = patch.loading ?? false
    store.messages = [
      USER_MESSAGE,
      OLD_ANSWER,
      { ...USER_MESSAGE, id: 'm-user-2', content: '追问' },
      { ...OLD_ANSWER, id: 'm-answer-2', content: '第二条回答' },
    ]
    return store
  }

  it('只出现在最后一条助手消息上', () => {
    seed()
    const wrapper = mount(MessageList)
    const buttons = wrapper.findAll('.msg__regenerate')
    expect(buttons).toHaveLength(1)
    // 它属于最后那条消息（第二个助手气泡）
    const lastArticle = wrapper.findAll('.msg--assistant')[1]
    expect(lastArticle?.find('.msg__regenerate').exists()).toBe(true)
  })

  it('流式进行中不显示', async () => {
    const store = seed({ loading: true })
    const wrapper = mount(MessageList)
    await nextTick()
    expect(store.isLoading).toBe(true)
    expect(wrapper.find('.msg__regenerate').exists()).toBe(false)
  })

  it('没有打开的笔记本时不显示', async () => {
    seed({ open: false })
    const wrapper = mount(MessageList)
    await nextTick()
    expect(wrapper.find('.msg__regenerate').exists()).toBe(false)
  })

  it('点了就发起重新生成（不新增气泡）', async () => {
    chatApi.streamNotebookChat.mockImplementation(async () => undefined)
    const store = seed()
    const wrapper = mount(MessageList)

    await wrapper.get('.msg__regenerate').trigger('click')
    await flushPromises()

    expect(chatApi.streamNotebookChat).toHaveBeenCalledTimes(1)
    const [, request] = chatApi.streamNotebookChat.mock.calls[0] as [string, Record<string, unknown>]
    expect(request.regenerate).toBe(true)
    expect(store.messages).toHaveLength(4)
  })
})
