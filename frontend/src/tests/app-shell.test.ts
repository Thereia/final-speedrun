// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'

const api = vi.hoisted(() => ({
  listNotebooks: vi.fn(),
  createNotebook: vi.fn(),
  getNotebook: vi.fn(),
  renameNotebook: vi.fn(),
  deleteNotebook: vi.fn(),
}))
const chatApi = vi.hoisted(() => ({
  streamNotebookChat: vi.fn(),
  listConversations: vi.fn(),
  loadConversationMessages: vi.fn(),
}))
const filesApi = vi.hoisted(() => ({
  uploadNotebookFile: vi.fn(),
  deleteNotebookFile: vi.fn(),
  downloadFileBlob: vi.fn(),
  setNotebookFileEnabled: vi.fn(),
}))

vi.mock('../api/notebooks', () => api)
vi.mock('../api/chat', () => chatApi)
vi.mock('../api/files', () => filesApi)
vi.mock('../api/index', () => ({
  default: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
  AUTH_LOGOUT_EVENT: 'auth:logout',
  AUTH_TOKEN_REFRESHED_EVENT: 'auth:tokens-refreshed',
}))

import AppShell from '../views/AppShell.vue'
import App from '../App.vue'
import { useAuthStore } from '../stores/auth'
import { usePreviewStore } from '../stores/preview'
import type { NotebookDetail, NotebookSummary } from '../api/notebooks'

function summary(patch: Partial<NotebookSummary> = {}): NotebookSummary {
  return {
    notebook_id: 'nb-1',
    title: '操作系统复习',
    created_at: '2026-11-17T08:00:00Z',
    updated_at: '2026-11-17T09:00:00Z',
    file_count: 2,
    ...patch,
  }
}

function detail(patch: Partial<NotebookDetail> = {}): NotebookDetail {
  return {
    notebook_id: 'nb-1',
    title: '操作系统复习',
    created_at: '2026-11-17T08:00:00Z',
    files: [],
    ...patch,
  }
}

function mountShell() {
  const pinia = createPinia()
  setActivePinia(pinia)
  return mount(AppShell, { global: { plugins: [pinia] } })
}

function dialogInput(): HTMLInputElement {
  const input = document.body.querySelector<HTMLInputElement>('.text-input-dialog__input')
  if (!input) {
    throw new Error('找不到文本输入弹层')
  }
  return input
}

async function typeIntoDialog(value: string): Promise<void> {
  const input = dialogInput()
  input.value = value
  input.dispatchEvent(new Event('input'))
  await flushPromises()
}

async function clickConfirm(dialog: 'text-input-dialog' | 'confirm-dialog'): Promise<void> {
  const button = document.body.querySelector<HTMLButtonElement>(`.${dialog}__button--confirm`)
  if (!button) {
    throw new Error(`找不到确认按钮：${dialog}`)
  }
  button.click()
  await flushPromises()
}

beforeEach(() => {
  localStorage.clear()
  localStorage.setItem('access_token', 'token-1')
  localStorage.setItem('username', 'alice')
  vi.clearAllMocks()
  api.listNotebooks.mockResolvedValue([summary()])
  api.createNotebook.mockResolvedValue(summary({ notebook_id: 'nb-2', title: '数据结构' }))
  api.getNotebook.mockImplementation((id: string) =>
    Promise.resolve(detail({ notebook_id: id, title: id === 'nb-2' ? '数据结构' : '操作系统复习' })),
  )
  api.renameNotebook.mockResolvedValue(true)
  api.deleteNotebook.mockResolvedValue(true)
  chatApi.listConversations.mockResolvedValue([])
  chatApi.loadConversationMessages.mockResolvedValue([])
})

afterEach(() => {
  document.body.innerHTML = ''
})

describe('单页壳：空态、进入、切换', () => {
  it('登录后直接进入第一个笔记本，没有空的入口页', async () => {
    const wrapper = mountShell()
    await flushPromises()

    expect(wrapper.find('.shell__rail').exists()).toBe(true)
    expect(wrapper.find('.shell__side').exists()).toBe(true)
    expect(api.getNotebook).toHaveBeenCalledWith('nb-1')
    expect(localStorage.getItem('notebook_active_id')).toBe('nb-1')
    expect(wrapper.find('.empty__title').exists()).toBe(false)
    // 旧的卡片墙不该再出现
    expect(wrapper.find('.notebooks-home').exists()).toBe(false)
  })

  it('一个笔记本都没有时，自动建一个默认本并直接进问答页', async () => {
    api.listNotebooks.mockResolvedValue([])
    api.createNotebook.mockResolvedValue(summary({ notebook_id: 'nb-2', title: '我的笔记本' }))

    const wrapper = mountShell()
    await flushPromises()

    expect(api.createNotebook).toHaveBeenCalledWith('我的笔记本')
    expect(api.getNotebook).toHaveBeenCalledWith('nb-2')
    expect(localStorage.getItem('notebook_active_id')).toBe('nb-2')
    expect(wrapper.find('.shell__rail').exists()).toBe(true)
    expect(wrapper.find('.empty__title').exists()).toBe(false)
  })

  it('自动建本失败时只留一条顶栏提示，不出现独立引导页', async () => {
    api.listNotebooks.mockResolvedValue([])
    api.createNotebook.mockRejectedValue(new Error('boom'))

    const wrapper = mountShell()
    await flushPromises()

    expect(wrapper.find('.shell__notice').exists()).toBe(true)
    expect(wrapper.text()).toContain('boom')
    // 引导页（hero / 居中空态）已经彻底删除
    expect(wrapper.find('.empty').exists()).toBe(false)
    expect(wrapper.find('.empty__title').exists()).toBe(false)
  })

  it('从顶栏下拉切换笔记本会重新拉取会话', async () => {
    localStorage.setItem('notebook_active_id', 'nb-1')
    api.listNotebooks.mockResolvedValue([
      summary(),
      summary({ notebook_id: 'nb-2', title: '数据结构', file_count: 0 }),
    ])

    const wrapper = mountShell()
    await flushPromises()

    await wrapper.get('.nb-trigger').trigger('click')
    const rows = wrapper.findAll('.nb-row__open')
    expect(rows).toHaveLength(2)
    await rows[1].trigger('click')
    await flushPromises()

    expect(api.getNotebook).toHaveBeenCalledWith('nb-2')
    expect(chatApi.listConversations).toHaveBeenCalledWith('nb-2')
    expect(localStorage.getItem('notebook_active_id')).toBe('nb-2')
  })
})

describe('单页壳：笔记本增删改', () => {
  it('新建后直接进入新笔记本', async () => {
    api.listNotebooks.mockResolvedValue([])
    const wrapper = mountShell()
    await flushPromises()

    await wrapper.get('.nb-trigger').trigger('click')
    await wrapper.get('.nb-menu__new').trigger('click')
    await typeIntoDialog('数据结构')
    await clickConfirm('text-input-dialog')

    expect(api.createNotebook).toHaveBeenCalledWith('数据结构')
    expect(localStorage.getItem('notebook_active_id')).toBe('nb-2')
    expect(api.getNotebook).toHaveBeenCalledWith('nb-2')
  })

  it('重命名走弹层，输入框带原名字', async () => {
    const wrapper = mountShell()
    await flushPromises()

    await wrapper.get('.nb-trigger').trigger('click')
    await wrapper.findAll('.nb-row__act')[0].trigger('click')
    expect(dialogInput().value).toBe('操作系统复习')

    await typeIntoDialog('OS 复习')
    await clickConfirm('text-input-dialog')

    expect(api.renameNotebook).toHaveBeenCalledWith('nb-1', 'OS 复习')
  })

  it('删除当前笔记本后回到空态并清掉本地记录', async () => {
    localStorage.setItem('notebook_active_id', 'nb-1')
    const wrapper = mountShell()
    await flushPromises()

    await wrapper.get('.nb-trigger').trigger('click')
    await wrapper.findAll('.nb-row__act')[1].trigger('click')
    await clickConfirm('confirm-dialog')

    expect(api.deleteNotebook).toHaveBeenCalledWith('nb-1')
    expect(localStorage.getItem('notebook_active_id')).toBeNull()
    expect(wrapper.find('.shell__notice').exists()).toBe(true)
    expect(wrapper.text()).toContain('还没有可用的笔记本')
  })
})

describe('右栏：资料与原文', () => {
  it('没打开原文时右栏只放资料面板，不留常驻占位', async () => {
    const wrapper = mountShell()
    await flushPromises()

    const side = wrapper.get('.shell__side')
    expect(side.find('.file-panel').exists()).toBe(true)
    // 原型没有「原文」占位页：没点角标时不该出现假纸张
    expect(wrapper.find('.shell__viewer-empty').exists()).toBe(false)
    expect(wrapper.find('.shell__paper').exists()).toBe(false)
    expect(side.text()).not.toContain('还没有打开原文')
    expect(side.classes()).not.toContain('shell__side--preview')
  })

  it('点角标后资料与原文并存，关闭原文回到只有资料', async () => {
    const wrapper = mountShell()
    await flushPromises()
    const preview = usePreviewStore()

    preview.open({ notebookId: 'nb-1', fileId: 'f-1', title: '讲义.pdf', page: 3 })
    await flushPromises()

    const opened = wrapper.get('.shell__side')
    expect(opened.find('.source-viewer').exists()).toBe(true)
    expect(opened.find('.file-panel').exists()).toBe(true)
    expect(opened.classes()).toContain('shell__side--preview')

    preview.close()
    await flushPromises()

    const closed = wrapper.get('.shell__side')
    expect(wrapper.find('.source-viewer').exists()).toBe(false)
    expect(closed.classes()).not.toContain('shell__side--preview')
    expect(closed.find('.file-panel').exists()).toBe(true)
    expect(wrapper.find('.shell__viewer-empty').exists()).toBe(false)
  })
})

describe('登录态', () => {
  it('未登录显示登录页，没有壳', async () => {
    localStorage.clear()
    const pinia = createPinia()
    setActivePinia(pinia)
    const wrapper = mount(App, { global: { plugins: [pinia] } })
    await flushPromises()

    expect(wrapper.find('.login').exists()).toBe(true)
    expect(wrapper.find('.shell').exists()).toBe(false)
  })

  it('账户菜单里的退出会清掉凭据并回登录页', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    const wrapper = mount(App, { global: { plugins: [pinia] } })
    await flushPromises()

    await wrapper.get('.account__trigger').trigger('click')
    const logout = wrapper.findAll('.account__item').find((item) => item.text() === '退出登录')
    expect(logout).toBeTruthy()
    await logout?.trigger('click')
    await flushPromises()

    expect(useAuthStore().isLoggedIn).toBe(false)
    expect(wrapper.find('.login').exists()).toBe(true)
    expect(localStorage.getItem('access_token')).toBeNull()
    expect(localStorage.getItem('notebook_active_id')).toBeNull()
  })
})
