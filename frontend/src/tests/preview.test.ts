// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { mount } from '@vue/test-utils'

vi.mock('../api/chat', () => ({
  streamNotebookChat: vi.fn(),
  listConversations: vi.fn().mockResolvedValue([]),
  loadConversationMessages: vi.fn().mockResolvedValue([]),
}))
vi.mock('../api/files', () => ({
  uploadNotebookFile: vi.fn(),
  deleteNotebookFile: vi.fn(),
  downloadFileBlob: vi.fn(),
  setNotebookFileEnabled: vi.fn(),
}))

import MessageList from '../components/ChatBox/MessageList.vue'
import { useChatStore } from '../stores/chat'
import { usePreviewStore } from '../stores/preview'
import type { Message } from '../types'

function answer(): Message {
  return {
    id: 'm-1',
    role: 'assistant',
    content: '结论见 [E1]。',
    timestamp: '2026-11-24T12:00:00Z',
    sources: [
      {
        doc_title: '实验指导书.pdf',
        chunk_index: 0,
        score: 0.9,
        content: '原文',
        file_id: 'f-1',
        page_number: 12,
        number: 1,
      },
    ],
  }
}

describe('引用预览', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    localStorage.clear()
  })

  it('点正文角标后，右栏查看器拿到文件与页码', async () => {
    const chatStore = useChatStore()
    chatStore.notebookId = 'nb-1'
    chatStore.messages = [answer()]
    const preview = usePreviewStore()

    const wrapper = mount(MessageList)
    await wrapper.get('a.citation').trigger('click')

    expect(preview.isOpen).toBe(true)
    expect(preview.target).toEqual({
      notebookId: 'nb-1',
      fileId: 'f-1',
      title: '实验指导书.pdf',
      page: 12,
    })
  })

  it('旧消息没有 file_id 时也打开预览，交给查看器说明', async () => {
    const chatStore = useChatStore()
    chatStore.notebookId = 'nb-1'
    const message = answer()
    message.sources = [
      { doc_title: '旧资料.pdf', chunk_index: 0, score: 0.8, content: '片段' },
    ]
    chatStore.messages = [message]
    const preview = usePreviewStore()

    const wrapper = mount(MessageList)
    await wrapper.get('a.citation').trigger('click')

    expect(preview.isOpen).toBe(true)
    expect(preview.target?.fileId).toBe('')
  })

  it('关闭后不再有预览目标', () => {
    const preview = usePreviewStore()
    preview.open({ notebookId: 'nb-1', fileId: 'f-1', title: 'a.pdf', page: null })
    preview.close()
    expect(preview.isOpen).toBe(false)
    expect(preview.target).toBeNull()
  })
})
