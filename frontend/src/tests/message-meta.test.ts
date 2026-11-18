// @vitest-environment jsdom
import { beforeEach, describe, expect, it } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { mount } from '@vue/test-utils'
import { useChatStore } from '../stores/chat'
import MessageList from '../components/ChatBox/MessageList.vue'

function seedMessage(patch: Record<string, unknown>) {
  const store = useChatStore()
  store.messages = [
    {
      id: 'm1',
      role: 'assistant',
      content: '按讲义，(n-1)·q。',
      timestamp: new Date().toISOString(),
      ...patch,
    } as never,
  ]
  return store
}

describe('消息的元信息展示', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    localStorage.clear()
  })

  it('每条消息都显示时间', () => {
    seedMessage({})
    const wrapper = mount(MessageList)

    const time = wrapper.find('.msg__time')
    expect(time.exists()).toBe(true)
    expect(time.text()).toMatch(/\d{1,2}:\d{2}/)
  })

  it('跨天的消息带上日期，当天只显示时分', () => {
    const today = seedMessage({})
    const sameDay = mount(MessageList)
    const sameDayText = sameDay.find('.msg__time').text()
    expect(today.messages.length).toBe(1)
    // 当天：只有 HH:MM，不含日期分隔
    expect(sameDayText.includes('-')).toBe(false)

    seedMessage({ timestamp: '2026-01-02T03:04:05.000Z' })
    const otherDay = mount(MessageList)
    expect(otherDay.find('.msg__time').text()).toMatch(/\d{2}-\d{2}/)
  })

  it('助手消息展示本轮流程，且默认折叠', () => {
    seedMessage({
      stages: ['加载偏好', '检索文档', '选择工具', '组织回答'],
      selected_tools: ['knowledge_explainer', 'quiz_generator'],
    })
    const wrapper = mount(MessageList)

    const box = wrapper.find('.msg__trace')
    expect(box.exists()).toBe(true)
    // <details> 折叠时子节点仍在 DOM 里，只能靠 open 属性判断是否展开
    expect(box.attributes('open')).toBeUndefined()
    expect(box.text()).toContain('本轮流程')
    expect(box.text()).toContain('4') // 阶段数
  })

  it('展开后能看到每个阶段与用到的工具', async () => {
    seedMessage({
      stages: ['检索文档', '组织回答'],
      selected_tools: ['knowledge_explainer'],
    })
    const wrapper = mount(MessageList)

    await wrapper.find('.msg__trace summary').trigger('click')

    const body = wrapper.find('.msg__trace-body')
    expect(wrapper.find('.msg__trace').attributes('open')).toBeDefined()
    expect(body.text()).toContain('检索文档')
    expect(body.text()).toContain('组织回答')
    expect(body.text()).toContain('knowledge_explainer')
  })

  it('没有流程信息时不渲染空的流程框', () => {
    seedMessage({ stages: [], selected_tools: [] })
    const wrapper = mount(MessageList)
    expect(wrapper.find('.msg__trace').exists()).toBe(false)
  })

  it('工具那一行是「工具：a、b」；没有工具时整行不渲染', async () => {
    seedMessage({
      stages: ['选择工具'],
      selected_tools: ['knowledge_explainer', 'quiz_generator'],
    })
    const wrapper = mount(MessageList)
    await wrapper.find('.msg__trace summary').trigger('click')

    expect(wrapper.get('.msg__trace-tools').text()).toBe(
      '工具：knowledge_explainer、quiz_generator',
    )

    // 空数组不能写成「工具：无」
    seedMessage({ stages: ['选择工具'], selected_tools: [] })
    const empty = mount(MessageList)
    await empty.find('.msg__trace summary').trigger('click')
    expect(empty.find('.msg__trace-tools').exists()).toBe(false)
  })

  it('用户消息不渲染流程框', () => {
    const store = useChatStore()
    store.messages = [
      { id: 'u1', role: 'user', content: '问题', timestamp: new Date().toISOString() },
    ] as never
    const wrapper = mount(MessageList)
    expect(wrapper.find('.msg__trace').exists()).toBe(false)
  })
})

describe('回答的来源性质要标清楚', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    localStorage.clear()
  })

  it('没有检索片段时明确告知「未使用任何文件」', () => {
    seedMessage({ sources: [] })
    const wrapper = mount(MessageList)
    expect(wrapper.find('.msg__no-source').exists()).toBe(true)
    expect(wrapper.text()).toContain('未使用任何文件')
  })

  it('有检索片段时不显示这句（避免自相矛盾）', () => {
    seedMessage({
      sources: [{ doc_title: '操作系统', chunk_index: 0, score: 0.9, content: '时间片' }],
    })
    const wrapper = mount(MessageList)
    expect(wrapper.find('.msg__no-source').exists()).toBe(false)
  })
})

describe('知识点灰块必须有标签', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    localStorage.clear()
  })

  it('知识点区块显示「知识点」标签，避免被当成参考来源', () => {
    seedMessage({ knowledge_points: ['时间片', '调度算法'] })
    const wrapper = mount(MessageList)
    const chips = wrapper.find('.msg__chips')
    expect(chips.exists()).toBe(true)
    expect(chips.text()).toContain('知识点')
    expect(wrapper.findAll('.chip')).toHaveLength(2)
  })
})
