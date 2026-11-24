// @vitest-environment jsdom
import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import NotebookList from '../components/ChatBox/NotebookList.vue'
import type { NotebookSummary } from '../api/notebooks'

const NOTEBOOKS: NotebookSummary[] = [
  {
    notebook_id: 'nb-1',
    title: '矩阵的秩',
    created_at: '2026-11-17T08:00:00Z',
    updated_at: '2026-11-17T08:05:00Z',
    last_message_at: '2026-11-17T08:05:00Z',
    file_count: 3,
    message_count: 4,
    is_pinned: false,
    is_archived: false,
  },
  {
    notebook_id: 'nb-2',
    title: '',
    created_at: '2026-11-16T08:00:00Z',
    updated_at: '2026-11-16T08:00:00Z',
    last_message_at: null,
    file_count: 0,
    message_count: 0,
    is_pinned: false,
    is_archived: false,
  },
]

function mountList(active: string | null = null, notebooks = NOTEBOOKS, loading = false) {
  return mount(NotebookList, {
    props: {
      notebooks,
      activeNotebookId: active,
      loading,
    },
  })
}

const PINNED: NotebookSummary = {
  notebook_id: 'nb-pin',
  title: '置顶的笔记本',
  created_at: '2026-11-15T08:00:00Z',
  updated_at: '2026-11-15T08:05:00Z',
  last_message_at: '2026-11-15T08:05:00Z',
  file_count: 1,
  message_count: 6,
  is_pinned: true,
  is_archived: false,
}

/** 打开某一行的「⋯」菜单 */
async function openMenu(wrapper: ReturnType<typeof mountList>, index = 0) {
  await wrapper.findAll('.notebook-list__trigger')[index]?.trigger('click')
}

describe('笔记本列表（笔记本单层）', () => {
  it('显示标题、文件数、消息数、时间，空标题有兜底', () => {
    const wrapper = mountList()

    const items = wrapper.findAll('.notebook-list__item')
    expect(items).toHaveLength(2)
    expect(items[0]?.text()).toContain('矩阵的秩')
    expect(items[0]?.text()).toContain('3 个文件')
    expect(items[0]?.text()).toContain('4 条')
    expect(items[1]?.text()).toContain('未命名笔记本')
    expect(items[1]?.text()).toContain('0 条')
  })

  it('当前笔记本高亮并标记 aria-current', () => {
    const wrapper = mountList('nb-2')

    const items = wrapper.findAll('.notebook-list__item')
    expect(items[0]?.classes()).not.toContain('notebook-list__item--active')
    expect(items[1]?.classes()).toContain('notebook-list__item--active')
    expect(items[1]?.attributes('aria-current')).toBe('true')
  })

  it('点击笔记本发出 select；点新笔记本发出 create', async () => {
    const wrapper = mountList()

    await wrapper.findAll('.notebook-list__item')[0]?.trigger('click')
    expect(wrapper.emitted('select')).toEqual([['nb-1']])

    await wrapper.get('.notebook-list__create').trigger('click')
    expect(wrapper.emitted('create')).toEqual([[]])
  })

  it('没有笔记本时给出引导文案', () => {
    const wrapper = mountList(null, [])

    expect(wrapper.text()).toContain('还没有笔记本')
  })

  it('加载中且列表为空时显示加载中', () => {
    const wrapper = mountList(null, [], true)

    expect(wrapper.text()).toContain('加载中')
  })
})

describe('笔记本管理入口', () => {
  it('「⋯」就地展开菜单：重命名 / 置顶 / 归档 / 删除', async () => {
    const wrapper = mountList()

    expect(wrapper.find('.notebook-list__actions').exists()).toBe(false)
    await openMenu(wrapper)

    const items = wrapper.findAll('[role="menuitem"]')
    expect(items.map((item) => item.text())).toEqual(['重命名', '置顶', '归档', '删除'])
    expect(wrapper.get('.notebook-list__trigger').attributes('aria-expanded')).toBe('true')
  })

  it('已置顶笔记本显示「已置顶」标记，菜单里是「取消置顶」', async () => {
    const wrapper = mountList(null, [PINNED])

    expect(wrapper.get('.notebook-list__pin').text()).toBe('已置顶')
    await openMenu(wrapper)

    const actions = wrapper.findAll('[role="menuitem"]')
    expect(actions[1]?.text()).toBe('取消置顶')

    await actions[1]?.trigger('click')
    expect(wrapper.emitted('pin')).toEqual([['nb-pin', false]])
  })

  it('点「置顶」发出 pin(id, true) 并收起菜单', async () => {
    const wrapper = mountList()
    await openMenu(wrapper)

    await wrapper.findAll('[role="menuitem"]')[1]?.trigger('click')

    expect(wrapper.emitted('pin')).toEqual([['nb-1', true]])
    expect(wrapper.find('.notebook-list__actions').exists()).toBe(false)
  })

  it('重命名走行内 input：预填原标题，Enter 提交', async () => {
    const wrapper = mountList()
    await openMenu(wrapper)
    await wrapper.findAll('[role="menuitem"]')[0]?.trigger('click')

    const input = wrapper.get('.notebook-list__rename')
    expect((input.element as HTMLInputElement).value).toBe('矩阵的秩')

    await input.setValue('矩阵的秩（复习）')
    await input.trigger('keydown', { key: 'Enter' })

    expect(wrapper.emitted('rename')).toEqual([['nb-1', '矩阵的秩（复习）']])
    expect(wrapper.find('.notebook-list__rename').exists()).toBe(false)
  })

  it('Esc 取消重命名：不提交，回到普通行', async () => {
    const wrapper = mountList()
    await openMenu(wrapper)
    await wrapper.findAll('[role="menuitem"]')[0]?.trigger('click')

    const input = wrapper.get('.notebook-list__rename')
    await input.setValue('写了一半')
    await input.trigger('keydown', { key: 'Escape' })

    expect(wrapper.emitted('rename')).toBeUndefined()
    expect(wrapper.find('.notebook-list__rename').exists()).toBe(false)
    expect(wrapper.find('.notebook-list__item').exists()).toBe(true)
  })

  it('失焦即提交（与 Enter 一致）', async () => {
    const wrapper = mountList()
    await openMenu(wrapper)
    await wrapper.findAll('[role="menuitem"]')[0]?.trigger('click')

    const input = wrapper.get('.notebook-list__rename')
    await input.setValue('失焦改名')
    await input.trigger('blur')

    expect(wrapper.emitted('rename')).toEqual([['nb-1', '失焦改名']])
  })

  it('标题没改或改成空白时不发请求，只收起输入框', async () => {
    const wrapper = mountList()
    await openMenu(wrapper)
    await wrapper.findAll('[role="menuitem"]')[0]?.trigger('click')

    const input = wrapper.get('.notebook-list__rename')
    await input.setValue('   ')
    await input.trigger('keydown', { key: 'Enter' })

    expect(wrapper.emitted('rename')).toBeUndefined()
    expect(wrapper.find('.notebook-list__rename').exists()).toBe(false)
  })

  it('删除先自绘确认：取消不发请求', async () => {
    const wrapper = mountList()
    await openMenu(wrapper)
    await wrapper.findAll('[role="menuitem"]')[3]?.trigger('click')

    const confirm = wrapper.get('.notebook-list__confirm')
    expect(confirm.text()).toContain('确认删除？')

    await wrapper.get('.notebook-list__confirm-cancel').trigger('click')

    expect(wrapper.emitted('remove')).toBeUndefined()
    expect(wrapper.find('.notebook-list__confirm').exists()).toBe(false)
    expect(wrapper.find('.notebook-list__item').exists()).toBe(true)
  })

  it('确认删除发出 remove', async () => {
    const wrapper = mountList()
    await openMenu(wrapper)
    await wrapper.findAll('[role="menuitem"]')[3]?.trigger('click')

    await wrapper.get('.notebook-list__confirm-delete').trigger('click')

    expect(wrapper.emitted('remove')).toEqual([['nb-1']])
  })

  it('点「归档」发出 archive(id, true)', async () => {
    const wrapper = mountList()
    await openMenu(wrapper)

    await wrapper.findAll('[role="menuitem"]')[2]?.trigger('click')

    expect(wrapper.emitted('archive')).toEqual([['nb-1', true]])
  })
})
