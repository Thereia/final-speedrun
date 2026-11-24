// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia, type Pinia } from 'pinia'
import { mount } from '@vue/test-utils'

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

describe('历史消息也要显示本轮选中的工具', () => {
  let pinia: Pinia

  beforeEach(() => {
    pinia = createPinia()
    setActivePinia(pinia)
    localStorage.clear()
    chatApi.streamNotebookChat.mockReset()
    chatApi.loadNotebookMessages.mockReset().mockResolvedValue([])
    api.listNotebooks.mockReset().mockResolvedValue([])
    api.getNotebook.mockReset().mockResolvedValue({
      notebook_id: 'nb-1',
      title: '矩阵',
      created_at: '2026-11-17T08:00:00Z',
      files: [],
    })
  })

  it('GET messages 返回的 selected_tools 映射进消息，并渲染成「工具：…」', async () => {
    // 后端契约：assistant 消息带数组，user 消息与旧消息是 null
    chatApi.loadNotebookMessages.mockResolvedValue([
      {
        role: 'user',
        content: '2PL 能避免死锁吗？',
        created_at: '2026-11-17T08:00:00Z',
        sources: null,
        stages: null,
        selected_tools: null,
      },
      {
        role: 'assistant',
        content: '不能。',
        created_at: '2026-11-17T08:01:00Z',
        sources: null,
        stages: ['检索文档', '选择工具'],
        selected_tools: ['knowledge_explainer', 'exam_point_analyzer'],
      },
    ])

    const store = useNotebooksStore()
    await store.openNotebook('nb-1')

    expect(store.messages[1]?.selected_tools).toEqual([
      'knowledge_explainer',
      'exam_point_analyzer',
    ])
    expect(store.messages[0]?.selected_tools).toBeUndefined()

    const wrapper = mount(MessageList, { global: { plugins: [pinia] } })
    const traces = wrapper.findAll('.msg__trace')
    expect(traces).toHaveLength(1)
    expect(traces[0]?.text()).toContain('工具：knowledge_explainer、exam_point_analyzer')
  })

  it('旧消息的 selected_tools 是 null：不渲染工具行，也不报错', async () => {
    chatApi.loadNotebookMessages.mockResolvedValue([
      {
        role: 'assistant',
        content: '旧回答',
        created_at: '2026-11-16T08:00:00Z',
        sources: null,
        stages: ['组织回答'],
        selected_tools: null,
      },
    ])

    const store = useNotebooksStore()
    await store.openNotebook('nb-1')

    expect(store.messages[0]?.selected_tools).toBeUndefined()
    const wrapper = mount(MessageList, { global: { plugins: [pinia] } })
    expect(wrapper.find('.msg__trace').exists()).toBe(true)
    expect(wrapper.find('.msg__trace-tools').exists()).toBe(false)
  })
})
