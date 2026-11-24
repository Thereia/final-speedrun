// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { defineComponent, h } from 'vue'
import { createPinia, setActivePinia } from 'pinia'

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

import NotebookList from '../components/ChatBox/NotebookList.vue'
import { ApiRequestError } from '../api/index'
import { useNotebooksStore } from '../stores/notebooks'
import type { NotebookDetail, NotebookSummary } from '../api/notebooks'

function notebook(patch: Partial<NotebookSummary> & { notebook_id: string }): NotebookSummary {
  return {
    title: '笔记本',
    created_at: '2026-11-17T08:00:00Z',
    updated_at: '2026-11-17T08:05:00Z',
    last_message_at: '2026-11-17T08:05:00Z',
    file_count: 1,
    message_count: 2,
    is_pinned: false,
    is_archived: false,
    ...patch,
  }
}

function detail(notebookId: string): NotebookDetail {
  return {
    notebook_id: notebookId,
    title: '笔记本',
    created_at: '2026-11-17T08:00:00Z',
    files: [],
  }
}

/** 按 AppShell 的接法把组件接到真实 store 上：事件 → store 方法 → 组件重渲染 */
const Harness = defineComponent({
  setup() {
    const store = useNotebooksStore()
    return () =>
      h(NotebookList, {
        notebooks: store.notebooks,
        activeNotebookId: store.currentNotebookId,
        loading: store.isLoadingList,
        onSelect: (id: string) => void store.openNotebook(id),
        onCreate: () => void store.createNotebook('新的笔记本'),
        onRename: (id: string, title: string) => void store.renameNotebook(id, title),
        onPin: (id: string, pinned: boolean) => void store.setPinned(id, pinned),
        onArchive: (id: string, archived: boolean) => void store.setArchived(id, archived),
        onRemove: (id: string) => void store.deleteNotebook(id),
      })
  },
})

function mountList() {
  const pinia = createPinia()
  setActivePinia(pinia)
  const store = useNotebooksStore()
  const wrapper = mount(Harness, { global: { plugins: [pinia] } })
  return { store, wrapper }
}

/** 打开某一行的「⋯」菜单 */
async function openMenu(wrapper: ReturnType<typeof mountList>['wrapper'], index = 0) {
  await wrapper.findAll('.notebook-list__trigger')[index]?.trigger('click')
}

describe('笔记本归档（一本就是一段对话）', () => {
  beforeEach(() => {
    localStorage.clear()
    api.listNotebooks.mockReset().mockResolvedValue([])
    api.getNotebook.mockReset().mockImplementation((id: string) =>
      Promise.resolve(detail(id)),
    )
    api.updateNotebook.mockReset()
    api.deleteNotebook.mockReset()
    chatApi.streamNotebookChat.mockReset()
    chatApi.loadNotebookMessages.mockReset().mockResolvedValue([])
  })

  it('菜单点「归档」调用 PATCH，行移入已归档分组', async () => {
    const { store, wrapper } = mountList()
    store.notebooks = [
      notebook({ notebook_id: 'nb-1', title: '线性代数' }),
      notebook({ notebook_id: 'nb-2', title: '概率论' }),
    ]
    await store.openNotebook('nb-1')
    await flushPromises()

    api.updateNotebook.mockResolvedValue(
      notebook({ notebook_id: 'nb-1', title: '线性代数', is_archived: true }),
    )
    expect(wrapper.findAll('.notebook-list__item')).toHaveLength(2)

    await openMenu(wrapper, 0)
    const actions = wrapper.findAll('[role="menuitem"]')
    expect(actions.map((item) => item.text())).toEqual(['重命名', '置顶', '归档', '删除'])
    await actions[2]?.trigger('click')
    await flushPromises()

    expect(api.updateNotebook).toHaveBeenCalledWith('nb-1', { is_archived: true })
    expect(store.notebooks.find((item) => item.notebook_id === 'nb-1')?.is_archived).toBe(true)
    // 不强制切换当前打开的笔记本
    expect(store.currentNotebookId).toBe('nb-1')
    // 未归档组只剩 nb-2；已归档组默认折叠，nb-1 暂时不可见
    expect(wrapper.findAll('.notebook-list__item')).toHaveLength(1)
    expect(wrapper.text()).toContain('概率论')
    expect(wrapper.text()).not.toContain('线性代数')
    expect(wrapper.get('.notebook-list__group-toggle').text()).toContain('已归档（1）')
    expect(wrapper.get('.notebook-list__group-toggle').attributes('aria-expanded')).toBe('false')
  })

  it('已归档分组默认折叠，点标题展开后可见', async () => {
    const { store, wrapper } = mountList()
    store.notebooks = [
      notebook({ notebook_id: 'nb-1', title: '线性代数', is_archived: true }),
      notebook({ notebook_id: 'nb-2', title: '概率论' }),
    ]
    await flushPromises()

    expect(wrapper.text()).not.toContain('线性代数')
    expect(wrapper.findAll('.notebook-list__item')).toHaveLength(1)

    await wrapper.get('.notebook-list__group-toggle').trigger('click')

    expect(wrapper.get('.notebook-list__group-toggle').attributes('aria-expanded')).toBe('true')
    expect(wrapper.findAll('.notebook-list__item')).toHaveLength(2)
    expect(wrapper.text()).toContain('线性代数')

    // 再点一次收起
    await wrapper.get('.notebook-list__group-toggle').trigger('click')
    expect(wrapper.findAll('.notebook-list__item')).toHaveLength(1)
    expect(wrapper.text()).not.toContain('线性代数')
    expect(store.currentNotebookId).toBeNull()
  })

  it('已归档行只给「取消归档 / 删除」，取消归档后回到未归档分组', async () => {
    const { store, wrapper } = mountList()
    store.notebooks = [notebook({ notebook_id: 'nb-1', title: '线性代数', is_archived: true })]
    api.updateNotebook.mockResolvedValue(
      notebook({ notebook_id: 'nb-1', title: '线性代数', is_archived: false }),
    )
    await flushPromises()

    await wrapper.get('.notebook-list__group-toggle').trigger('click')
    await openMenu(wrapper, 0)

    const actions = wrapper.findAll('[role="menuitem"]')
    expect(actions.map((item) => item.text())).toEqual(['取消归档', '删除'])
    await actions[0]?.trigger('click')
    await flushPromises()

    expect(api.updateNotebook).toHaveBeenCalledWith('nb-1', { is_archived: false })
    // 归档组空了，分组标题整体消失，行回到未归档组直接可见
    expect(wrapper.find('.notebook-list__group-toggle').exists()).toBe(false)
    expect(wrapper.findAll('.notebook-list__item')).toHaveLength(1)
    expect(wrapper.text()).toContain('线性代数')
    expect(store.notebooks[0]?.is_archived).toBe(false)
  })

  it('归档失败（404）按「笔记本已不存在」处理，行从列表消失', async () => {
    const { store, wrapper } = mountList()
    store.notebooks = [notebook({ notebook_id: 'nb-1', title: '线性代数' })]
    api.updateNotebook.mockRejectedValue(new ApiRequestError('笔记本不存在', 404))
    await flushPromises()

    await openMenu(wrapper, 0)
    await wrapper.findAll('[role="menuitem"]')[2]?.trigger('click')
    await flushPromises()

    expect(store.errorMessage).toBe('笔记本已不存在')
    expect(store.notebooks).toEqual([])
    expect(wrapper.findAll('.notebook-list__item')).toHaveLength(0)
    expect(wrapper.find('.notebook-list__group-toggle').exists()).toBe(false)
    expect(wrapper.text()).toContain('还没有笔记本')
  })
})
