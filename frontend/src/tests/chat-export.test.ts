// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'

import ChatBox from '../components/ChatBox/index.vue'
import { useChatStore } from '../stores/chat'
import type { Message } from '../types'

const MESSAGES: Message[] = [
  { id: 'm1', role: 'user', content: '2PL 能避免死锁吗？', timestamp: '2026-11-18T09:00:00Z' },
  {
    id: 'm2',
    role: 'assistant',
    content: '# 结论\n\n不能。',
    timestamp: '2026-11-18T09:00:42Z',
    knowledge_points: ['2PL 不能避免死锁'],
    selected_tools: ['knowledge_explainer'],
    sources: [
      { doc_title: '数据库系统原理.docx', chunk_index: 0, score: 0.5, content: '原文片段' },
    ],
  },
]

describe('会话导出入口', () => {
  let created: Blob | null
  let downloadedName: string | null

  beforeEach(() => {
    setActivePinia(createPinia())
    localStorage.clear()
    created = null
    downloadedName = null

    Object.defineProperty(URL, 'createObjectURL', {
      configurable: true,
      value: vi.fn((blob: Blob) => {
        created = blob
        return 'blob:mock'
      }),
    })
    Object.defineProperty(URL, 'revokeObjectURL', {
      configurable: true,
      value: vi.fn(),
    })
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      downloadedName = this.download
    })
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('导出当前会话：内容含全部消息，不含知识点与检索片段', async () => {
    const store = useChatStore()
    store.notebookId = 'nb-1'
    store.messages = MESSAGES
    store.conversations = [
      {
        conversation_id: 'c-1',
        title: '期末复习',
        created_at: '2026-11-18T09:00:00Z',
        last_message_at: '2026-11-18T09:00:42Z',
        message_count: 2,
        is_pinned: false,
        is_archived: false,
      },
    ]
    store.activeConversationId = 'c-1'

    const wrapper = mount(ChatBox)
    await wrapper.get('.chat-box__export').trigger('click')
    await flushPromises()

    expect(created).not.toBeNull()
    const text = await created!.text()
    expect(text).toContain('# 期末复习')
    expect(text).toContain('2PL 能避免死锁吗？')
    expect(text).toContain('# 结论')
    expect(text).toContain('不能。')
    expect(text).not.toContain('知识点')
    expect(text).not.toContain('检索到的相关片段')
    expect(text).not.toContain('数据库系统原理.docx')
    expect(text).not.toContain('knowledge_explainer')
    expect(downloadedName).toMatch(/^期末复习-\d{8}\.md$/)
  })

  it('一条消息都没有时导出按钮不可用', () => {
    const store = useChatStore()
    store.notebookId = 'nb-1'
    store.messages = []

    const wrapper = mount(ChatBox)
    expect(wrapper.get('.chat-box__export').attributes('disabled')).toBeDefined()
  })
})
