// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'

import MessageList from '../components/ChatBox/MessageList.vue'
import { useNotebooksStore } from '../stores/notebooks'

const CONTENT = '2PL 不能避免死锁。\n\n**严格 2PL** 也不能。'

function seedAssistant(extra: Record<string, unknown> = {}) {
  const store = useNotebooksStore()
  store.messages = [
    {
      id: 'm1',
      role: 'user',
      content: '2PL 能避免死锁吗？',
      timestamp: '2026-11-18T09:00:00Z',
    },
    {
      id: 'm2',
      role: 'assistant',
      content: CONTENT,
      timestamp: '2026-11-18T09:00:42Z',
      knowledge_points: ['2PL 不能避免死锁'],
      selected_tools: ['knowledge_explainer'],
      sources: [
        { doc_title: '数据库系统原理.docx', chunk_index: 0, score: 0.5, content: '原文片段' },
      ],
      stages: ['检索文档', '组织回答'],
      ...extra,
    },
  ] as never
}

describe('回答的复制按钮', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    localStorage.clear()
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
    // @ts-expect-error jsdom 默认没有 clipboard，测完清掉
    delete navigator.clipboard
    // @ts-expect-error execCommand 同样不是 jsdom 默认实现
    delete document.execCommand
  })

  it('只复制 markdown 正文，不带知识点 / 检索片段 / 工具这些界面文字', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText },
      configurable: true,
    })
    seedAssistant()

    const wrapper = mount(MessageList)
    await wrapper.get('.msg__copy').trigger('click')
    await flushPromises()

    expect(writeText).toHaveBeenCalledTimes(1)
    const copied = writeText.mock.calls[0]?.[0] as string
    expect(copied).toBe(CONTENT)
    expect(copied).not.toContain('知识点')
    expect(copied).not.toContain('检索到的相关片段')
    expect(copied).not.toContain('数据库系统原理.docx')
    expect(copied).not.toContain('knowledge_explainer')
  })

  it('复制成功后按钮短暂变成「已复制」，1.5 秒后恢复', async () => {
    vi.useFakeTimers()
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText: vi.fn().mockResolvedValue(undefined) },
      configurable: true,
    })
    seedAssistant()

    const wrapper = mount(MessageList)
    await wrapper.get('.msg__copy').trigger('click')
    await flushPromises()
    expect(wrapper.get('.msg__copy').text()).toBe('已复制')

    vi.advanceTimersByTime(1500)
    await flushPromises()
    expect(wrapper.get('.msg__copy').text()).toBe('复制')
  })

  it('clipboard 不可用时退回 execCommand', async () => {
    const execCommand = vi.fn().mockReturnValue(true)
    // 给 jsdom 装上退化路径需要的方法（类型上 Document 本来就有 execCommand）
    document.execCommand = execCommand
    seedAssistant()

    const wrapper = mount(MessageList)
    await wrapper.get('.msg__copy').trigger('click')
    await flushPromises()

    expect(execCommand).toHaveBeenCalledWith('copy')
    expect(wrapper.get('.msg__copy').text()).toBe('已复制')
    // 临时 textarea 不能留在页面上
    expect(document.querySelector('textarea[readonly]')).toBeNull()
  })

  it('两条路都失败时显示「复制失败」，不静默', async () => {
    // 让退化路径也失败
    document.execCommand = vi.fn().mockReturnValue(false)
    seedAssistant()

    const wrapper = mount(MessageList)
    await wrapper.get('.msg__copy').trigger('click')
    await flushPromises()

    expect(wrapper.get('.msg__copy').text()).toBe('复制失败')
  })

  it('流式进行中的消息不给复制按钮（正文还没收完）', () => {
    seedAssistant({ streaming: true })
    const wrapper = mount(MessageList)
    expect(wrapper.find('.msg__copy').exists()).toBe(false)
  })
})
