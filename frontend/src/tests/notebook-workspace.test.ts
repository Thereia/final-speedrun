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
const filesApi = vi.hoisted(() => ({
  uploadNotebookFile: vi.fn(),
  deleteNotebookFile: vi.fn(),
}))
const chatApi = vi.hoisted(() => ({
  streamNotebookChat: vi.fn(),
  listConversations: vi.fn(),
  loadConversationMessages: vi.fn(),
}))

vi.mock('../api/notebooks', () => api)
vi.mock('../api/files', () => filesApi)
vi.mock('../api/chat', () => chatApi)

import NotebookWorkspace from '../views/NotebookWorkspace.vue'
import type { NotebookDetail } from '../api/notebooks'
import type { ConversationSummary } from '../types'

function detail(patch: Partial<NotebookDetail> = {}): NotebookDetail {
  return {
    notebook_id: 'nb-1',
    title: '操作系统复习',
    created_at: '2026-11-17T08:00:00Z',
    files: [
      {
        file_id: 'f-1',
        title: 'os-ch3.docx',
        doc_type: 'docx',
        chunk_count: 3,
        added_at: '2026-11-17T08:10:00Z',
      },
      {
        file_id: 'f-2',
        title: 'os-ch4.pdf',
        doc_type: 'pdf',
        chunk_count: 7,
        added_at: '2026-11-17T08:20:00Z',
      },
    ],
    ...patch,
  }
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

function mountWorkspace() {
  const pinia = createPinia()
  setActivePinia(pinia)
  return mount(NotebookWorkspace, {
    props: { notebookId: 'nb-1' },
    global: { plugins: [pinia] },
  })
}

describe('笔记本工作区（文件 + 会话 + 对话）', () => {
  beforeEach(() => {
    localStorage.clear()
    api.getNotebook.mockReset().mockResolvedValue(detail())
    api.listNotebooks.mockReset().mockResolvedValue([])
    filesApi.uploadNotebookFile.mockReset()
    filesApi.deleteNotebookFile.mockReset()
    chatApi.listConversations.mockReset().mockResolvedValue([CONVERSATION])
    chatApi.loadConversationMessages.mockReset().mockResolvedValue([
      { role: 'user', content: '进程和线程的区别？', created_at: '2026-11-17T08:00:00Z', sources: null },
      { role: 'assistant', content: '线程是调度的基本单位。', created_at: '2026-11-17T08:01:00Z', sources: null },
    ])
    chatApi.streamNotebookChat.mockReset()
  })

  it('进入后拉详情：标题、文件列表与对话区', async () => {
    const wrapper = mountWorkspace()
    await flushPromises()

    expect(api.getNotebook).toHaveBeenCalledWith('nb-1')
    expect(wrapper.get('.workspace__title').text()).toBe('操作系统复习')
    expect(wrapper.findAll('.file-panel__item')).toHaveLength(2)
    expect(wrapper.text()).toContain('os-ch3.docx')
    expect(wrapper.text()).toContain('3 切片')
    expect(wrapper.find('.chat-box').exists()).toBe(true)
    // 勾选框存在，但语义是「启停」而非「选择」；类别下拉已彻底删除
    expect(wrapper.find('select').exists()).toBe(false)
    expect(wrapper.findAll('input[type="checkbox"]').length).toBeGreaterThan(0)
  })

  it('左栏显示会话列表，点会话加载历史消息', async () => {
    const wrapper = mountWorkspace()
    await flushPromises()

    expect(chatApi.listConversations).toHaveBeenCalledWith('nb-1')
    expect(wrapper.text()).toContain('进程与线程')

    await wrapper.findAll('.conversation-list__item')[0]?.trigger('click')
    await flushPromises()

    expect(chatApi.loadConversationMessages).toHaveBeenCalledWith('nb-1', 'conv-1')
    expect(wrapper.text()).toContain('进程和线程的区别？')
    expect(wrapper.text()).toContain('线程是调度的基本单位。')
  })

  it('没有文件时左栏给出说明，仍可上传', async () => {
    api.getNotebook.mockResolvedValue(detail({ files: [] }))

    const wrapper = mountWorkspace()
    await flushPromises()

    expect(wrapper.get('.file-panel').text()).toContain('还没有文件')
    expect(wrapper.find('input[type="file"]').exists()).toBe(true)
  })

  it('点返回发出 back 事件', async () => {
    const wrapper = mountWorkspace()
    await flushPromises()

    await wrapper.get('.workspace__back').trigger('click')

    expect(wrapper.emitted('back')).toEqual([[]])
  })
})
