// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { defineComponent, h } from 'vue'
import { createPinia, setActivePinia } from 'pinia'

const api = vi.hoisted(() => ({
  streamNotebookChat: vi.fn(),
  listConversations: vi.fn(),
  loadConversationMessages: vi.fn(),
  updateConversation: vi.fn(),
  deleteConversation: vi.fn(),
}))

vi.mock('../api/chat', () => api)

import ConversationList from '../components/ChatBox/ConversationList.vue'
import { ApiRequestError } from '../api/index'
import { useChatStore } from '../stores/chat'
import type { ConversationSummary } from '../types'

function conversation(
  patch: Partial<ConversationSummary> & { conversation_id: string },
): ConversationSummary {
  return {
    title: '会话',
    created_at: '2026-11-17T08:00:00Z',
    last_message_at: '2026-11-17T08:05:00Z',
    message_count: 2,
    is_pinned: false,
    is_archived: false,
    ...patch,
  }
}

/** 按 NotebookWorkspace 的接法把组件接到真实 store 上：事件 → store 方法 → 组件重渲染 */
const Harness = defineComponent({
  setup() {
    const store = useChatStore()
    return () =>
      h(ConversationList, {
        conversations: store.conversations,
        activeConversationId: store.activeConversationId,
        loading: store.isLoadingConversations,
        onSelect: (id: string) => void store.selectConversation(id),
        onCreate: () => store.startNewConversation(),
        onRename: (id: string, title: string) => void store.renameConversation(id, title),
        onPin: (id: string, pinned: boolean) => void store.pinConversation(id, pinned),
        onArchive: (id: string, archived: boolean) =>
          void store.archiveConversation(id, archived),
        onRemove: (id: string) => void store.removeConversation(id),
      })
  },
})

function mountList() {
  const pinia = createPinia()
  setActivePinia(pinia)
  const store = useChatStore()
  const wrapper = mount(Harness, { global: { plugins: [pinia] } })
  return { store, wrapper }
}

/** 打开某一行的「⋯」菜单 */
async function openMenu(wrapper: ReturnType<typeof mountList>['wrapper'], index = 0) {
  await wrapper.findAll('.conversation-list__trigger')[index]?.trigger('click')
}

describe('会话归档', () => {
  beforeEach(() => {
    localStorage.clear()
    api.streamNotebookChat.mockReset()
    api.listConversations.mockReset().mockResolvedValue([])
    api.loadConversationMessages.mockReset().mockResolvedValue([])
    api.updateConversation.mockReset()
    api.deleteConversation.mockReset()
  })

  it('菜单点「归档」调用 PATCH，行移入已归档分组', async () => {
    api.listConversations.mockResolvedValue([
      conversation({ conversation_id: 'c-1', title: '线性代数' }),
      conversation({ conversation_id: 'c-2', title: '概率论' }),
    ])
    api.updateConversation.mockResolvedValue(
      conversation({ conversation_id: 'c-1', title: '线性代数', is_archived: true }),
    )

    const { store, wrapper } = mountList()
    await store.loadForNotebook('nb-1')
    // 当前会话就是 c-1：归档后不能把用户切到别的会话
    store.activeConversationId = 'c-1'
    await flushPromises()

    expect(wrapper.findAll('.conversation-list__item')).toHaveLength(2)

    await openMenu(wrapper, 0)
    const actions = wrapper.findAll('[role="menuitem"]')
    expect(actions.map((item) => item.text())).toEqual(['重命名', '置顶', '归档', '删除'])
    await actions[2]?.trigger('click')
    await flushPromises()

    expect(api.updateConversation).toHaveBeenCalledWith('nb-1', 'c-1', { is_archived: true })
    expect(store.conversations.find((item) => item.conversation_id === 'c-1')?.is_archived).toBe(
      true,
    )
    // 不强制切换当前会话
    expect(store.activeConversationId).toBe('c-1')
    // 未归档组只剩 c-2；已归档组默认折叠，c-1 暂时不可见
    expect(wrapper.findAll('.conversation-list__item')).toHaveLength(1)
    expect(wrapper.text()).toContain('概率论')
    expect(wrapper.text()).not.toContain('线性代数')
    expect(wrapper.get('.conversation-list__group-toggle').text()).toContain('已归档（1）')
    expect(wrapper.get('.conversation-list__group-toggle').attributes('aria-expanded')).toBe(
      'false',
    )
  })

  it('已归档分组默认折叠，点标题展开后可见', async () => {
    api.listConversations.mockResolvedValue([
      conversation({ conversation_id: 'c-1', title: '线性代数', is_archived: true }),
      conversation({ conversation_id: 'c-2', title: '概率论' }),
    ])

    const { store, wrapper } = mountList()
    await store.loadForNotebook('nb-1')
    await flushPromises()

    expect(wrapper.text()).not.toContain('线性代数')
    expect(wrapper.findAll('.conversation-list__item')).toHaveLength(1)

    await wrapper.get('.conversation-list__group-toggle').trigger('click')

    expect(wrapper.get('.conversation-list__group-toggle').attributes('aria-expanded')).toBe('true')
    expect(wrapper.findAll('.conversation-list__item')).toHaveLength(2)
    expect(wrapper.text()).toContain('线性代数')

    // 再点一次收起
    await wrapper.get('.conversation-list__group-toggle').trigger('click')
    expect(wrapper.findAll('.conversation-list__item')).toHaveLength(1)
    expect(wrapper.text()).not.toContain('线性代数')
  })

  it('已归档行只给「取消归档 / 删除」，取消归档后回到未归档分组', async () => {
    api.listConversations.mockResolvedValue([
      conversation({ conversation_id: 'c-1', title: '线性代数', is_archived: true }),
    ])
    api.updateConversation.mockResolvedValue(
      conversation({ conversation_id: 'c-1', title: '线性代数', is_archived: false }),
    )

    const { store, wrapper } = mountList()
    await store.loadForNotebook('nb-1')
    await flushPromises()

    await wrapper.get('.conversation-list__group-toggle').trigger('click')
    await openMenu(wrapper, 0)

    const actions = wrapper.findAll('[role="menuitem"]')
    expect(actions.map((item) => item.text())).toEqual(['取消归档', '删除'])
    await actions[0]?.trigger('click')
    await flushPromises()

    expect(api.updateConversation).toHaveBeenCalledWith('nb-1', 'c-1', { is_archived: false })
    // 归档组空了，分组标题整体消失，行回到未归档组直接可见
    expect(wrapper.find('.conversation-list__group-toggle').exists()).toBe(false)
    expect(wrapper.findAll('.conversation-list__item')).toHaveLength(1)
    expect(wrapper.text()).toContain('线性代数')
    expect(store.conversations[0]?.is_archived).toBe(false)
  })

  it('归档失败（404）按「会话已不存在」处理，行从列表消失', async () => {
    api.listConversations.mockResolvedValue([
      conversation({ conversation_id: 'c-1', title: '线性代数' }),
    ])
    api.updateConversation.mockRejectedValue(new ApiRequestError('会话不存在', 404))

    const { store, wrapper } = mountList()
    await store.loadForNotebook('nb-1')
    await flushPromises()

    await openMenu(wrapper, 0)
    await wrapper.findAll('[role="menuitem"]')[2]?.trigger('click')
    await flushPromises()

    expect(store.errorMessage).toBe('会话已不存在')
    expect(store.conversations).toEqual([])
    expect(wrapper.findAll('.conversation-list__item')).toHaveLength(0)
    expect(wrapper.find('.conversation-list__group-toggle').exists()).toBe(false)
    expect(wrapper.text()).toContain('还没有历史会话')
  })
})
