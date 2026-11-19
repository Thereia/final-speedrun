// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import { nextTick } from 'vue'

const api = vi.hoisted(() => ({
  listNotebooks: vi.fn(),
  createNotebook: vi.fn(),
  getNotebook: vi.fn(),
  renameNotebook: vi.fn(),
  deleteNotebook: vi.fn(),
}))

vi.mock('../api/notebooks', () => api)

import NotebooksHome from '../views/NotebooksHome.vue'
import type { NotebookSummary } from '../api/notebooks'

function summary(patch: Partial<NotebookSummary> = {}): NotebookSummary {
  return {
    notebook_id: 'nb-1',
    title: '操作系统复习',
    created_at: '2026-11-17T08:00:00Z',
    updated_at: '2026-11-17T09:00:00Z',
    file_count: 3,
    ...patch,
  }
}

function mountHome() {
  const pinia = createPinia()
  setActivePinia(pinia)
  return mount(NotebooksHome, { global: { plugins: [pinia] } })
}

/** 弹层 Teleport 到 body，wrapper 里查不到，只能从 document 取 */
function bySelector<T extends Element>(selector: string): T {
  const element = document.body.querySelector<T>(selector)
  if (!element) {
    throw new Error(`找不到元素：${selector}`)
  }
  return element
}

function dialogButton(dialog: 'text-input-dialog' | 'confirm-dialog', kind: 'confirm' | 'cancel'): HTMLButtonElement {
  return bySelector<HTMLButtonElement>(`.${dialog}__button--${kind}`)
}

async function clickDialogButton(
  dialog: 'text-input-dialog' | 'confirm-dialog',
  kind: 'confirm' | 'cancel',
): Promise<void> {
  dialogButton(dialog, kind).click()
  await nextTick()
}

afterEach(() => {
  document.body.innerHTML = ''
})

describe('笔记本列表页', () => {
  beforeEach(() => {
    localStorage.clear()
    // 先还原 prompt/confirm 之类的 spy，再重置 API 替身（restoreAllMocks 会清掉 vi.fn 的实现）
    vi.restoreAllMocks()
    api.listNotebooks.mockReset().mockResolvedValue([])
    api.createNotebook.mockReset()
    api.renameNotebook.mockReset()
    api.deleteNotebook.mockReset()
  })

  it('没有笔记本时显示空态并写清用途', async () => {
    const wrapper = mountHome()
    await flushPromises()

    const empty = wrapper.get('.notebooks-home__empty')
    expect(empty.text()).toContain('还没有笔记本')
    // 不只是一句「还没有」：讲清建来干什么、一个本能放什么
    expect(empty.text()).toContain('新建一个笔记本，把课程材料传进去')
    expect(empty.text()).toContain('同一门课的多份 PDF / DOCX')
    expect(wrapper.findAll('.notebook-card')).toHaveLength(0)
  })

  it('卡片显示标题、创建时间与来源数', async () => {
    api.listNotebooks.mockResolvedValue([
      summary(),
      summary({ notebook_id: 'nb-2', title: '数据结构', file_count: 0 }),
    ])

    const wrapper = mountHome()
    await flushPromises()

    const cards = wrapper.findAll('.notebook-card')
    expect(cards).toHaveLength(2)
    expect(cards[0]?.text()).toContain('操作系统复习')
    expect(cards[0]?.text()).toContain('3 个来源')
    expect(cards[0]?.get('.notebook-card__date').text()).toMatch(/^\d{4}-\d{2}-\d{2}$/)
    expect(cards[1]?.text()).toContain('0 个来源')
  })

  it('创建成功后直接发出 open 进入新笔记本的工作区', async () => {
    api.createNotebook.mockResolvedValue(
      summary({ notebook_id: 'nb-9', title: '操作系统复习' }),
    )
    const wrapper = mountHome()
    await flushPromises()

    await wrapper.get('.notebooks-home__primary').trigger('click')
    await wrapper.get('.notebooks-home__create-input').setValue('操作系统复习')
    await wrapper.get('.notebooks-home__create').trigger('submit')
    await flushPromises()

    // 复用卡片的 open 事件，省掉「再点一次卡片」这一步
    expect(wrapper.emitted('open')).toEqual([['nb-9']])
  })

  it('创建失败时留在列表并显示错误，不发出 open', async () => {
    api.createNotebook.mockRejectedValue(new Error('标题重复'))
    const wrapper = mountHome()
    await flushPromises()

    await wrapper.get('.notebooks-home__primary').trigger('click')
    await wrapper.get('.notebooks-home__create-input').setValue('操作系统复习')
    await wrapper.get('.notebooks-home__create').trigger('submit')
    await flushPromises()

    expect(wrapper.emitted('open')).toBeUndefined()
    expect(wrapper.get('[role="alert"]').text()).toContain('标题重复')
  })

  it('有笔记本时网格里补一张同尺寸的「新建笔记本」占位卡', async () => {
    api.listNotebooks.mockResolvedValue([summary()])
    const wrapper = mountHome()
    await flushPromises()

    // 一张真实卡片 + 一张占位卡，同处一个网格，尺寸由网格统一拉伸
    expect(wrapper.findAll('.notebooks-home__grid-item')).toHaveLength(2)
    expect(wrapper.findAll('.notebook-card')).toHaveLength(1)
    const placeholder = wrapper.get('.notebooks-home__placeholder')
    expect(placeholder.text()).toContain('新建笔记本')

    await placeholder.trigger('click')
    expect(wrapper.find('.notebooks-home__create').exists()).toBe(true)
  })

  it('空态里创建成功后卡片立刻出现在列表', async () => {
    api.createNotebook.mockResolvedValue(
      summary({ notebook_id: 'nb-9', title: '操作系统复习' }),
    )
    const wrapper = mountHome()
    await flushPromises()

    await wrapper.get('.notebooks-home__empty .notebooks-home__primary').trigger('click')
    await wrapper.get('.notebooks-home__create-input').setValue('操作系统复习')
    await wrapper.get('.notebooks-home__create').trigger('submit')
    await flushPromises()

    expect(api.createNotebook).toHaveBeenCalledWith('操作系统复习')
    expect(wrapper.findAll('.notebook-card')).toHaveLength(1)
    expect(wrapper.text()).toContain('操作系统复习')
    expect(wrapper.find('.notebooks-home__empty').exists()).toBe(false)
  })

  it('点卡片发出 open 事件（由 App 切到工作区）', async () => {
    api.listNotebooks.mockResolvedValue([summary()])
    const wrapper = mountHome()
    await flushPromises()

    await wrapper.get('[aria-label="打开笔记本 操作系统复习"]').trigger('click')

    expect(wrapper.emitted('open')).toEqual([['nb-1']])
  })

  it('菜单里的重命名走 PATCH 并更新卡片标题', async () => {
    api.listNotebooks.mockResolvedValue([summary()])
    api.renameNotebook.mockResolvedValue({
      notebook_id: 'nb-1',
      title: '操作系统（新）',
      updated_at: '2026-11-17T12:00:00Z',
    })

    const wrapper = mountHome()
    await flushPromises()

    const renameButton = wrapper
      .findAll('button')
      .find((button) => button.text() === '重命名')
    expect(renameButton).toBeTruthy()
    await renameButton?.trigger('click')
    await nextTick()

    const field = bySelector<HTMLInputElement>('.text-input-dialog__input')
    expect(field.value).toBe('操作系统复习')
    field.value = '操作系统（新）'
    field.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    await clickDialogButton('text-input-dialog', 'confirm')
    await flushPromises()

    expect(api.renameNotebook).toHaveBeenCalledWith('nb-1', '操作系统（新）')
    expect(wrapper.text()).toContain('操作系统（新）')
    expect(document.body.querySelector('.text-input-dialog')).toBeNull()
  })

  it('取消重命名时不发请求', async () => {
    api.listNotebooks.mockResolvedValue([summary()])

    const wrapper = mountHome()
    await flushPromises()

    const renameButton = wrapper.findAll('button').find((button) => button.text() === '重命名')
    await renameButton?.trigger('click')
    await nextTick()
    await clickDialogButton('text-input-dialog', 'cancel')
    await flushPromises()

    expect(api.renameNotebook).not.toHaveBeenCalled()
    expect(document.body.querySelector('.text-input-dialog')).toBeNull()
  })

  it('确认删除后卡片消失', async () => {
    api.listNotebooks.mockResolvedValue([summary()])
    api.deleteNotebook.mockResolvedValue(undefined)

    const wrapper = mountHome()
    await flushPromises()

    const deleteButton = wrapper.findAll('button').find((button) => button.text() === '删除')
    expect(deleteButton).toBeTruthy()
    await deleteButton?.trigger('click')
    await nextTick()

    // 文案与原生的 confirm 一字不差
    expect(bySelector<HTMLElement>('.confirm-dialog__message').textContent).toBe(
      '确定删除笔记本「操作系统复习」吗？笔记本内的文件会一并移除。',
    )
    await clickDialogButton('confirm-dialog', 'confirm')
    await flushPromises()

    expect(api.deleteNotebook).toHaveBeenCalledWith('nb-1')
    expect(wrapper.findAll('.notebook-card')).toHaveLength(0)
    expect(wrapper.find('.notebooks-home__empty').exists()).toBe(true)
  })

  it('取消删除时保留卡片', async () => {
    api.listNotebooks.mockResolvedValue([summary()])

    const wrapper = mountHome()
    await flushPromises()

    const deleteButton = wrapper.findAll('button').find((button) => button.text() === '删除')
    await deleteButton?.trigger('click')
    await nextTick()
    await clickDialogButton('confirm-dialog', 'cancel')
    await flushPromises()

    expect(api.deleteNotebook).not.toHaveBeenCalled()
    expect(wrapper.findAll('.notebook-card')).toHaveLength(1)
    expect(document.body.querySelector('.confirm-dialog')).toBeNull()
  })
})
