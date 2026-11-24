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
  api.createNotebook.mockResolvedValue(summary({ notebook_id: 'nb-2', title: '新的笔记本' }))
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
  delete document.documentElement.dataset.theme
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
    // 顶栏是新的笔记本切换器，不是旧的 nb-trigger 下拉
    expect(wrapper.find('.nb-trigger').exists()).toBe(false)
    expect(wrapper.get('.notebook-picker__trigger').text()).toContain('操作系统复习')
  })

  it('顶栏笔记本切换器列出全部笔记本，选中即切换（与左栏同一个当前本）', async () => {
    api.listNotebooks.mockResolvedValue([
      summary(),
      summary({ notebook_id: 'nb-2', title: '数据结构' }),
    ])

    const wrapper = mountShell()
    await flushPromises()

    await wrapper.get('.notebook-picker__trigger').trigger('click')
    const items = wrapper.findAll('.notebook-picker__item')
    expect(items.map((item) => item.get('.notebook-picker__item-name').text())).toEqual([
      '操作系统复习',
      '数据结构',
    ])
    expect(items[0]?.attributes('aria-checked')).toBe('true')

    await items[1]?.trigger('click')
    await flushPromises()

    expect(api.getNotebook).toHaveBeenCalledWith('nb-2')
    expect(chatApi.loadNotebookMessages).toHaveBeenCalledWith('nb-2')
    expect(localStorage.getItem('notebook_active_id')).toBe('nb-2')
    expect(wrapper.get('.notebook-picker__trigger').text()).toContain('数据结构')
    // 左栏与顶栏读同一个 currentNotebookId：高亮同步过去
    expect(wrapper.get('.notebook-list__item--active .notebook-list__item-title').text()).toBe(
      '数据结构',
    )
    expect(wrapper.findAll('.notebook-picker__item')).toHaveLength(0)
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

    const rows = wrapper.findAll('.notebook-list__item')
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

    await wrapper.findAll('.notebook-list__item')[1]?.trigger('click')
    await flushPromises()

    expect(wrapper.text()).not.toContain('上一本的答案')
  })
})

describe('单页壳：笔记本增删改', () => {
  it('新建笔记本后直接进入新笔记本', async () => {
    api.listNotebooks.mockResolvedValue([])

    const wrapper = mountShell()
    await flushPromises()

    await wrapper.get('.notebook-list__create').trigger('click')
    await flushPromises()

    expect(api.createNotebook).toHaveBeenCalledWith('新的笔记本')
    expect(localStorage.getItem('notebook_active_id')).toBe('nb-2')
    expect(api.getNotebook).toHaveBeenCalledWith('nb-2')
  })

  it('行内重命名走 PATCH，只带 title', async () => {
    const wrapper = mountShell()
    await flushPromises()

    await wrapper.get('.notebook-list__trigger').trigger('click')
    const rename = wrapper.findAll('[role="menuitem"]')[0]
    expect(rename?.text()).toBe('重命名')
    await rename?.trigger('click')

    const input = wrapper.get('.notebook-list__rename')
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

    await wrapper.get('.notebook-list__trigger').trigger('click')
    const remove = wrapper.findAll('[role="menuitem"]')[3]
    expect(remove?.text()).toBe('删除')
    await remove?.trigger('click')
    await wrapper.get('.notebook-list__confirm-delete').trigger('click')
    await flushPromises()

    expect(api.deleteNotebook).toHaveBeenCalledWith('nb-1')
    expect(localStorage.getItem('notebook_active_id')).toBeNull()
    expect(wrapper.find('.shell__notice').exists()).toBe(true)
    expect(wrapper.text()).toContain('还没有可用的笔记本')
  })

  it('工作区只留一个本地键（没有第二层对话键）', async () => {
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

describe('单页壳：原型对齐（产物 / 资料统计 / 主题）', () => {
  const shellFiles = [
    {
      file_id: 'f-1',
      title: '第10章 事务与并发控制.pdf',
      doc_type: 'pdf',
      chunk_count: 48,
      added_at: '2026-11-20T08:00:00Z',
      category: 'material' as const,
      is_enabled: true,
    },
    {
      file_id: 'f-2',
      title: '实验指导书.pdf',
      doc_type: 'pdf',
      chunk_count: 0,
      added_at: '2026-11-20T08:01:00Z',
      category: 'exam' as const,
    },
  ]

  it('左栏「产物」区有 3 条注明占位的不可点击项', async () => {
    const wrapper = mountShell()
    await flushPromises()

    const items = wrapper.findAll('.artifact-rail__item')
    expect(items).toHaveLength(3)
    expect(items.every((item) => item.text().includes('占位'))).toBe(true)
    expect(items.map((item) => item.get('.artifact-rail__name-text').text())).toEqual([
      '实验三自测 · 题目集',
      '期末模拟 · 题目集',
      '2PL 讲解 · 视频脚本',
    ])
    for (const item of items) {
      // 占位入口不是按钮：没有点击动作，也不带 role
      expect(item.element.tagName).not.toBe('BUTTON')
      expect(item.element.tagName).not.toBe('A')
      expect(item.attributes('aria-disabled')).toBe('true')
      expect(item.attributes('role')).toBeUndefined()
    }
  })

  it('顶部资料统计按课件 / 试卷拆开，不再给一个总数', async () => {
    api.getNotebook.mockResolvedValue(detail({ files: shellFiles }))
    const wrapper = mountShell()
    await flushPromises()

    expect(wrapper.get('.chat-box__chip').text()).toBe('1 份课件 · 1 份试卷')
    expect(wrapper.text()).not.toContain('份资料')
  })

  it('对话区顶部没有「题目集」标签条', async () => {
    const wrapper = mountShell()
    await flushPromises()

    expect(wrapper.find('.shell__tabs').exists()).toBe(false)
    expect(wrapper.find('.shell__tab').exists()).toBe(false)
    expect(wrapper.get('.chat-box__header').text()).not.toContain('题目集')
  })

  it('顶栏可切三套主题：写 localStorage 并挂到 <html>', async () => {
    const wrapper = mountShell()
    await flushPromises()

    await wrapper.get('.shell__theme').trigger('click')
    const options = wrapper.findAll('.theme__item')
    expect(options.map((option) => option.text())).toEqual(['冷白', '墨夜', '纸墨'])

    await options[2].trigger('click')

    expect(localStorage.getItem('theme_preference')).toBe('paper')
    expect(document.documentElement.dataset.theme).toBe('paper')
    expect(wrapper.findAll('.theme__item')).toHaveLength(0)
  })
})
