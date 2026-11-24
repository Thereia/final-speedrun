// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'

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
    last_message_at: null,
    file_count: 2,
    message_count: 4,
    is_pinned: false,
    is_archived: false,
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

beforeEach(() => {
  localStorage.clear()
  localStorage.setItem('access_token', 'token-1')
  localStorage.setItem('username', 'alice')
  vi.clearAllMocks()
  api.listNotebooks.mockResolvedValue([summary()])
  api.createNotebook.mockResolvedValue(summary({ notebook_id: 'nb-2', title: '新的会话' }))
  api.getNotebook.mockImplementation((id: string) =>
    Promise.resolve(detail({ notebook_id: id, title: id === 'nb-2' ? '数据结构' : '操作系统复习' })),
  )
  api.updateNotebook.mockImplementation((id: string, patch: Record<string, unknown>) =>
    Promise.resolve(summary({ notebook_id: id, ...patch })),
  )
  api.deleteNotebook.mockResolvedValue(undefined)
  chatApi.loadNotebookMessages.mockResolvedValue([])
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
    expect(chatApi.loadNotebookMessages).toHaveBeenCalledWith('nb-1')
    expect(localStorage.getItem('notebook_active_id')).toBe('nb-1')
    expect(wrapper.find('.empty__title').exists()).toBe(false)
    // 旧的卡片墙不该再出现
    expect(wrapper.find('.notebooks-home').exists()).toBe(false)
    // 顶栏的笔记本下拉已合并进左栏
    expect(wrapper.find('.nb-trigger').exists()).toBe(false)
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

  it('从左栏切换笔记本：拉新详情与本本消息', async () => {
    api.listNotebooks.mockResolvedValue([
      summary(),
      summary({ notebook_id: 'nb-2', title: '数据结构', file_count: 0 }),
    ])

    const wrapper = mountShell()
    await flushPromises()

    const rows = wrapper.findAll('.session-list__item')
    expect(rows).toHaveLength(2)
    await rows[1]?.trigger('click')
    await flushPromises()

    expect(api.getNotebook).toHaveBeenCalledWith('nb-2')
    expect(chatApi.loadNotebookMessages).toHaveBeenCalledWith('nb-2')
    expect(localStorage.getItem('notebook_active_id')).toBe('nb-2')
  })

  it('刷新后回到上次打开的那一本', async () => {
    localStorage.setItem('notebook_active_id', 'nb-2')
    api.listNotebooks.mockResolvedValue([
      summary(),
      summary({ notebook_id: 'nb-2', title: '数据结构' }),
    ])

    mountShell()
    await flushPromises()

    expect(api.getNotebook).toHaveBeenCalledWith('nb-2')
    expect(chatApi.loadNotebookMessages).toHaveBeenCalledWith('nb-2')
    expect(api.getNotebook).not.toHaveBeenCalledWith('nb-1')
  })

  it('切本不残留上一本的消息', async () => {
    localStorage.setItem('notebook_active_id', 'nb-1')
    api.listNotebooks.mockResolvedValue([
      summary(),
      summary({ notebook_id: 'nb-2', title: '数据结构' }),
    ])
    chatApi.loadNotebookMessages.mockImplementation((id: string) =>
      Promise.resolve(
        id === 'nb-1'
          ? [
              {
                role: 'user',
                content: '上一本的问题',
                created_at: '2026-11-17T08:00:00Z',
                sources: null,
              },
              {
                role: 'assistant',
                content: '上一本的答案',
                created_at: '2026-11-17T08:01:00Z',
                sources: null,
              },
            ]
          : [],
      ),
    )

    const wrapper = mountShell()
    await flushPromises()
    expect(wrapper.text()).toContain('上一本的答案')

    await wrapper.findAll('.session-list__item')[1]?.trigger('click')
    await flushPromises()

    expect(wrapper.text()).not.toContain('上一本的答案')
  })
})

describe('单页壳：会话（笔记本）增删改', () => {
  it('新建会话后直接进入新笔记本', async () => {
    api.listNotebooks.mockResolvedValue([])

    const wrapper = mountShell()
    await flushPromises()

    await wrapper.get('.session-list__create').trigger('click')
    await flushPromises()

    expect(api.createNotebook).toHaveBeenCalledWith('新的会话')
    expect(localStorage.getItem('notebook_active_id')).toBe('nb-2')
    expect(api.getNotebook).toHaveBeenCalledWith('nb-2')
  })

  it('行内重命名走 PATCH，只带 title', async () => {
    const wrapper = mountShell()
    await flushPromises()

    await wrapper.get('.session-list__trigger').trigger('click')
    const rename = wrapper.findAll('[role="menuitem"]')[0]
    expect(rename?.text()).toBe('重命名')
    await rename?.trigger('click')

    const input = wrapper.get('.session-list__rename')
    expect((input.element as HTMLInputElement).value).toBe('操作系统复习')
    await input.setValue('OS 复习')
    await input.trigger('keydown', { key: 'Enter' })
    await flushPromises()

    expect(api.updateNotebook).toHaveBeenCalledWith('nb-1', { title: 'OS 复习' })
  })

  it('删除当前笔记本后回到空态并清掉本地记录', async () => {
    localStorage.setItem('notebook_active_id', 'nb-1')
    const wrapper = mountShell()
    await flushPromises()

    await wrapper.get('.session-list__trigger').trigger('click')
    const remove = wrapper.findAll('[role="menuitem"]')[3]
    expect(remove?.text()).toBe('删除')
    await remove?.trigger('click')
    await wrapper.get('.session-list__confirm-delete').trigger('click')
    await flushPromises()

    expect(api.deleteNotebook).toHaveBeenCalledWith('nb-1')
    expect(localStorage.getItem('notebook_active_id')).toBeNull()
    expect(wrapper.find('.shell__notice').exists()).toBe(true)
    expect(wrapper.text()).toContain('还没有可用的笔记本')
  })

  it('工作区只留一个本地键（没有第二层会话键）', async () => {
    mountShell()
    await flushPromises()

    const workspaceKeys = Object.keys(localStorage).filter(
      (key) => key === 'notebook_active_id' || key.startsWith('chat_conversation_id:'),
    )
    expect(workspaceKeys).toEqual(['notebook_active_id'])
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

  it('账户菜单里的退出会清掉凭据、本地单键并回登录页', async () => {
    localStorage.setItem('notebook_active_id', 'nb-1')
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
