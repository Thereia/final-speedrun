// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'

const api = vi.hoisted(() => ({
  listNotebooks: vi.fn(),
  createNotebook: vi.fn(),
  getNotebook: vi.fn(),
  renameNotebook: vi.fn(),
  deleteNotebook: vi.fn(),
}))
const chatApi = vi.hoisted(() => ({
  streamNotebookChat: vi.fn(),
  listConversations: vi.fn(),
  loadConversationMessages: vi.fn(),
}))

vi.mock('../api/notebooks', () => api)
vi.mock('../api/chat', () => chatApi)

import App from '../App.vue'
import type { NotebookSummary } from '../api/notebooks'
import type { ConversationSummary } from '../types'

const NOTEBOOK: NotebookSummary = {
  notebook_id: 'nb-1',
  title: '操作系统复习',
  created_at: '2026-11-17T08:00:00Z',
  updated_at: '2026-11-17T09:00:00Z',
  file_count: 2,
}

const CONVERSATION: ConversationSummary = {
  conversation_id: 'conv-1',
  title: '进程与线程',
  created_at: '2026-11-17T08:00:00Z',
  last_message_at: '2026-11-17T08:05:00Z',
  message_count: 2,
  is_pinned: false,
  is_archived: false,
}

function mountApp() {
  const pinia = createPinia()
  setActivePinia(pinia)
  return mount(App, { global: { plugins: [pinia] } })
}

describe('登录后的页面切换（列表 ⇄ 工作区）', () => {
  beforeEach(() => {
    localStorage.clear()
    localStorage.setItem('access_token', 'token-1')
    localStorage.setItem('username', 'alice')
    api.listNotebooks.mockReset().mockResolvedValue([NOTEBOOK])
    api.createNotebook.mockReset()
    api.getNotebook.mockReset().mockResolvedValue({
      notebook_id: 'nb-1',
      title: '操作系统复习',
      created_at: '2026-11-17T08:00:00Z',
      files: [],
    })
    chatApi.listConversations.mockReset().mockResolvedValue([])
    chatApi.loadConversationMessages.mockReset().mockResolvedValue([])
    chatApi.streamNotebookChat.mockReset()
  })

  it('登录后落在笔记本列表，而不是直接进对话', async () => {
    const wrapper = mountApp()
    await flushPromises()

    expect(wrapper.find('.notebooks-home').exists()).toBe(true)
    expect(wrapper.find('.notebook-card').exists()).toBe(true)
    expect(wrapper.find('.workspace').exists()).toBe(false)
    expect(wrapper.text()).toContain('新建笔记本')
  })

  it('点卡片进入工作区，点返回回到列表', async () => {
    const wrapper = mountApp()
    await flushPromises()

    await wrapper.get('[aria-label="打开笔记本 操作系统复习"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('.workspace').exists()).toBe(true)
    expect(wrapper.find('.notebooks-home').exists()).toBe(false)
    expect(api.getNotebook).toHaveBeenCalledWith('nb-1')
    expect(chatApi.listConversations).toHaveBeenCalledWith('nb-1')
    // 返回后本地记住的当前笔记本要被清掉
    expect(localStorage.getItem('notebook_active_id')).toBe('nb-1')

    await wrapper.get('.workspace__back').trigger('click')
    await flushPromises()

    expect(wrapper.find('.notebooks-home').exists()).toBe(true)
    expect(wrapper.find('.workspace').exists()).toBe(false)
    expect(wrapper.findAll('.notebook-card')).toHaveLength(1)
    expect(localStorage.getItem('notebook_active_id')).toBeNull()
  })

  it('刷新后按 localStorage 回到原笔记本、原会话与消息', async () => {
    localStorage.setItem('notebook_active_id', 'nb-1')
    localStorage.setItem('chat_conversation_id:nb-1', 'conv-1')
    chatApi.listConversations.mockResolvedValue([CONVERSATION])
    chatApi.loadConversationMessages.mockResolvedValue([
      { role: 'user', content: '进程和线程的区别？', created_at: '2026-11-17T08:00:00Z', sources: null },
      {
        role: 'assistant',
        content: '线程是调度的基本单位。',
        created_at: '2026-11-17T08:01:00Z',
        sources: null,
      },
    ])

    const wrapper = mountApp()
    await flushPromises()

    expect(wrapper.find('.workspace').exists()).toBe(true)
    expect(wrapper.find('.notebooks-home').exists()).toBe(false)
    expect(chatApi.loadConversationMessages).toHaveBeenCalledWith('nb-1', 'conv-1')
    expect(wrapper.text()).toContain('进程和线程的区别？')
    expect(wrapper.text()).toContain('线程是调度的基本单位。')
    expect(wrapper.text()).toContain('进程与线程')
  })

  it('新建笔记本成功后直接进入该笔记本的工作区，不用再点卡片', async () => {
    const created = {
      notebook_id: 'nb-2',
      title: '数据结构',
      created_at: '2026-11-17T10:00:00Z',
      updated_at: '2026-11-17T10:00:00Z',
      file_count: 0,
    }
    api.createNotebook.mockResolvedValue(created)
    api.getNotebook.mockResolvedValue({
      notebook_id: 'nb-2',
      title: '数据结构',
      created_at: '2026-11-17T10:00:00Z',
      files: [],
    })

    const wrapper = mountApp()
    await flushPromises()

    await wrapper.get('.notebooks-home__actions .notebooks-home__primary').trigger('click')
    await wrapper.get('.notebooks-home__create-input').setValue('数据结构')
    await wrapper.get('.notebooks-home__create').trigger('submit')
    await flushPromises()

    expect(wrapper.find('.workspace').exists()).toBe(true)
    expect(wrapper.find('.notebooks-home').exists()).toBe(false)
    expect(api.getNotebook).toHaveBeenCalledWith('nb-2')
    expect(localStorage.getItem('notebook_active_id')).toBe('nb-2')
  })

  it('未登录仍显示登录页', async () => {
    localStorage.clear()
    const wrapper = mountApp()

    expect(wrapper.find('.login').exists()).toBe(true)
    expect(wrapper.find('.notebooks-home').exists()).toBe(false)
  })
})
