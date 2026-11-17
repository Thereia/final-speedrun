// @vitest-environment jsdom
import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import ConversationList from '../components/ChatBox/ConversationList.vue'
import type { ConversationSummary } from '../types'

const CONVERSATIONS: ConversationSummary[] = [
  {
    conversation_id: 'conv-1',
    title: '矩阵的秩',
    created_at: '2026-11-17T08:00:00Z',
    last_message_at: '2026-11-17T08:05:00Z',
    message_count: 4,
  },
  {
    conversation_id: 'conv-2',
    title: '',
    created_at: '2026-11-16T08:00:00Z',
    last_message_at: null,
    message_count: 2,
  },
]

function mountList(active: string | null = null, conversations = CONVERSATIONS, loading = false) {
  return mount(ConversationList, {
    props: {
      conversations,
      activeConversationId: active,
      loading,
    },
  })
}

describe('会话列表', () => {
  it('显示标题、消息条数，空标题有兜底', () => {
    const wrapper = mountList()

    const items = wrapper.findAll('.conversation-list__item')
    expect(items).toHaveLength(2)
    expect(items[0]?.text()).toContain('矩阵的秩')
    expect(items[0]?.text()).toContain('4 条')
    expect(items[1]?.text()).toContain('未命名对话')
  })

  it('当前会话高亮并标记 aria-current', () => {
    const wrapper = mountList('conv-2')

    const items = wrapper.findAll('.conversation-list__item')
    expect(items[0]?.classes()).not.toContain('conversation-list__item--active')
    expect(items[1]?.classes()).toContain('conversation-list__item--active')
    expect(items[1]?.attributes('aria-current')).toBe('true')
  })

  it('点击会话发出 select；点新对话发出 create', async () => {
    const wrapper = mountList()

    await wrapper.findAll('.conversation-list__item')[0]?.trigger('click')
    expect(wrapper.emitted('select')).toEqual([['conv-1']])

    await wrapper.get('.conversation-list__create').trigger('click')
    expect(wrapper.emitted('create')).toEqual([[]])
  })

  it('没有会话时给出引导文案', () => {
    const wrapper = mountList(null, [])

    expect(wrapper.text()).toContain('还没有历史会话')
  })

  it('加载中且列表为空时显示加载中', () => {
    const wrapper = mountList(null, [], true)

    expect(wrapper.text()).toContain('加载中')
  })
})
