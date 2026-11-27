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
// 产物区在挂载时就按当前笔记本拉试题集：不 mock 会打到真实 axios 实例上
const quizSetsApi = vi.hoisted(() => ({
  listQuizSets: vi.fn(),
  createQuizSet: vi.fn(),
  getQuizSet: vi.fn(),
  renameQuizSet: vi.fn(),
  fillQuizSetFailures: vi.fn(),
  duplicateQuizSet: vi.fn(),
  deleteQuizSet: vi.fn(),
  quizTypeOf: (source: string) => (source === 'past_exam' ? 'past_exam_quiz' : 'material_quiz'),
}))
const quizzesApi = vi.hoisted(() => ({
  submitQuizAnswer: vi.fn(),
}))

vi.mock('../api/notebooks', () => api)
vi.mock('../api/chat', () => chatApi)
vi.mock('../api/files', () => filesApi)
vi.mock('../api/quiz-sets', () => quizSetsApi)
vi.mock('../api/quizzes', () => quizzesApi)
vi.mock('../api/index', () => ({
  default: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
  AUTH_LOGOUT_EVENT: 'auth:logout',
  AUTH_TOKEN_REFRESHED_EVENT: 'auth:tokens-refreshed',
}))

import AppShell from '../views/AppShell.vue'
import App from '../App.vue'
import { createRouter, createMemoryHistory } from 'vue-router'
import { routes } from '../router'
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
  quizSetsApi.listQuizSets.mockResolvedValue([])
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
    // 顶栏不再有第二套笔记本入口：切换只留左栏
    expect(wrapper.find('.nb-trigger').exists()).toBe(false)
    expect(wrapper.find('.notebook-picker').exists()).toBe(false)
    expect(wrapper.find('.notebook-picker__trigger').exists()).toBe(false)
    expect(wrapper.find('.shell__top').text()).not.toContain('未命名笔记本')
  })

  it('顶栏没有笔记本下拉，切换只走左栏（currentNotebookId 仍只有一份）', async () => {
    api.listNotebooks.mockResolvedValue([
      summary(),
      summary({ notebook_id: 'nb-2', title: '数据结构' }),
    ])

    const wrapper = mountShell()
    await flushPromises()

    // 左栏是唯一切换入口：顶栏连触发器都不渲染
    expect(wrapper.find('.notebook-picker').exists()).toBe(false)
    expect(wrapper.find('.notebook-picker__menu').exists()).toBe(false)

    const rows = wrapper.findAll('.notebook-list__item')
    expect(rows).toHaveLength(2)
    await rows[1]?.trigger('click')
    await flushPromises()

    expect(api.getNotebook).toHaveBeenCalledWith('nb-2')
    expect(chatApi.loadNotebookMessages).toHaveBeenCalledWith('nb-2')
    expect(localStorage.getItem('notebook_active_id')).toBe('nb-2')
    // 左栏高亮与对话区读的是同一个 currentNotebookId
    expect(wrapper.get('.notebook-list__item--active .notebook-list__item-title').text()).toBe(
      '数据结构',
    )
    expect(wrapper.get('.chat-box__title').text()).toBe('数据结构')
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
  // App.vue 渲染 <router-view>：装真路由表（memory history）并推到 '/'，
  // 否则工作台不挂载，测试会挂在 "Failed to resolve component: router-view"。
  async function mountApp() {
    const pinia = createPinia()
    setActivePinia(pinia)
    const router = createRouter({ history: createMemoryHistory(), routes })
    router.push('/')
    await router.isReady()
    return mount(App, { global: { plugins: [pinia, router] } })
  }

  it('未登录显示登录页，没有壳', async () => {
    localStorage.clear()
    const wrapper = await mountApp()
    await flushPromises()

    expect(wrapper.find('.login').exists()).toBe(true)
    expect(wrapper.find('.shell').exists()).toBe(false)
  })

  it('账户菜单里的退出会清掉凭据、本地单键并回登录页', async () => {
    localStorage.setItem('notebook_active_id', 'nb-1')
    const wrapper = await mountApp()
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

  it('左栏「产物」区跟当前笔记本拉试题集，视频仍是明确占位', async () => {
    quizSetsApi.listQuizSets.mockResolvedValue([
      {
        id: 'set-1',
        notebook_id: 'nb-1',
        title: '课件自测 · 11-25 22:03',
        source: 'material',
        difficulty: 'medium',
        requested_count: 1,
        generated_count: 1,
        failed_count: 0,
        status: 'completed',
        origin: 'generated',
        error_message: null,
        auto_retries_used: 0,
        created_at: '2026-11-25T14:03:00Z',
        started_at: '2026-11-25T14:03:00Z',
        completed_at: '2026-11-25T14:05:00Z',
      },
    ])
    const wrapper = mountShell()
    await flushPromises()

    // 进入的笔记本是 nb-1：产物区按它的 id 拉套卡，不是写死的数据
    expect(quizSetsApi.listQuizSets).toHaveBeenCalledWith('nb-1')
    const cards = wrapper.findAll('.artifact-rail__card--completed')
    expect(cards).toHaveLength(1)
    expect(cards[0]?.text()).toContain('课件自测')

    // 视频功能没做：占位行保留，且不可点
    const locked = wrapper.get('[data-artifact="video"]')
    expect(locked.attributes('aria-disabled')).toBe('true')
    expect(locked.text()).toContain('占位')
    expect(locked.element.tagName).not.toBe('BUTTON')
  })

  it('顶部资料统计按课件 / 试卷拆开，不再给一个总数', async () => {
    api.getNotebook.mockResolvedValue(detail({ files: shellFiles }))
    const wrapper = mountShell()
    await flushPromises()

    expect(wrapper.get('.chat-box__chip').text()).toBe('1 份课件 · 1 份试卷')
    // 这条断言的本意是「顶部那个 chip 不出现合并的『N 份资料』」，所以只看 chip。
    // 改成整页文本会把别处的「这份资料的知识点」（Q2 的折叠区标题）也算进来——
    // 那是简历式的误伤，不是这条用例要钉的东西。
    expect(wrapper.get('.chat-box__chip').text()).not.toContain('份资料')
  })

  it('对话区顶部没有「题目集」标签条', async () => {
    const wrapper = mountShell()
    await flushPromises()

    expect(wrapper.find('.shell__tabs').exists()).toBe(false)
    expect(wrapper.find('.shell__tab').exists()).toBe(false)
    expect(wrapper.get('.chat-box__header').text()).not.toContain('题目集')
  })

  it('顶栏主题按钮单击循环三套主题：写 localStorage 并挂到 <html>，不弹菜单', async () => {
    const wrapper = mountShell()
    await flushPromises()

    const button = wrapper.get('.shell__theme')
    expect(button.attributes('title')).toBe('当前：冷白，点击切换')
    expect(wrapper.find('.theme__menu').exists()).toBe(false)
    expect(wrapper.find('.theme__item').exists()).toBe(false)

    await button.trigger('click')
    expect(localStorage.getItem('theme_preference')).toBe('ink')
    expect(document.documentElement.dataset.theme).toBe('ink')
    expect(button.attributes('title')).toBe('当前：墨夜，点击切换')
    // 单击不该展开任何菜单：主题名只出现在按钮的 title / aria-label 上
    expect(wrapper.find('.theme__menu').exists()).toBe(false)
    expect(wrapper.get('.shell__top').find('[aria-haspopup="menu"]').exists()).toBe(false)

    await button.trigger('click')
    expect(localStorage.getItem('theme_preference')).toBe('paper')
    expect(document.documentElement.dataset.theme).toBe('paper')
    expect(button.attributes('aria-label')).toBe('当前：纸墨，点击切换')

    await button.trigger('click')
    expect(localStorage.getItem('theme_preference')).toBe('crisp')
    expect(document.documentElement.dataset.theme).toBe('crisp')
    expect(button.attributes('title')).toBe('当前：冷白，点击切换')
    expect(wrapper.find('.theme__menu').exists()).toBe(false)
  })
})

describe('左右栏拖动', () => {
  function firePointer(target: EventTarget, type: string, clientX: number): void {
    target.dispatchEvent(new MouseEvent(type, { clientX, button: 0, bubbles: true }))
  }

  function cssVar(wrapper: ReturnType<typeof mountShell>, name: string): string {
    return (wrapper.get('.shell__body').element as HTMLElement).style.getPropertyValue(name)
  }

  it('拖左栏手柄：拖动中实时改宽度，松手才落盘，刷新后恢复', async () => {
    const wrapper = mountShell()
    await flushPromises()

    const handle = wrapper.get('.shell__handle--rail')
    expect(handle.attributes('role')).toBe('separator')
    expect(cssVar(wrapper, '--rail-width')).toBe('264px')

    firePointer(handle.element, 'pointerdown', 300)
    firePointer(window, 'pointermove', 360)
    await wrapper.vm.$nextTick()

    expect(cssVar(wrapper, '--rail-width')).toBe('324px')
    // 拖动过程中不写 localStorage：只有松手才落盘
    expect(localStorage.getItem('layout_rail_width')).toBeNull()

    firePointer(window, 'pointerup', 360)
    await wrapper.vm.$nextTick()

    expect(localStorage.getItem('layout_rail_width')).toBe('324')

    wrapper.unmount()
    const remounted = mountShell()
    await flushPromises()
    expect(cssVar(remounted, '--rail-width')).toBe('324px')
  })

  it('拖右栏手柄：往左拖变宽，且夹在 320–680px', async () => {
    localStorage.setItem('layout_side_width', '9999')
    const wrapper = mountShell()
    await flushPromises()

    // 存进来的超界值也不能把布局撑坏
    expect(cssVar(wrapper, '--side-width')).toBe('680px')
    const handle = wrapper.get('.shell__handle--side')

    firePointer(handle.element, 'pointerdown', 1000)
    firePointer(window, 'pointermove', 900)
    await wrapper.vm.$nextTick()
    expect(cssVar(wrapper, '--side-width')).toBe('680px')

    firePointer(window, 'pointermove', 1400)
    await wrapper.vm.$nextTick()
    expect(cssVar(wrapper, '--side-width')).toBe('320px')

    firePointer(window, 'pointerup', 1400)
    await wrapper.vm.$nextTick()
    expect(localStorage.getItem('layout_side_width')).toBe('320')
  })

  it('右栏折叠后右栏手柄消失，网格退回两列', async () => {
    const wrapper = mountShell()
    await flushPromises()

    expect(wrapper.find('.shell__handle--side').exists()).toBe(true)
    await wrapper.get('.shell__collapse').trigger('click')

    const body = wrapper.get('.shell__body')
    expect(body.classes()).toContain('shell__body--collapsed')
    expect(wrapper.find('.shell__handle--side').exists()).toBe(false)
    expect(wrapper.find('.shell__handle--rail').exists()).toBe(true)
  })

  it('键盘左右键也能调宽度并落盘', async () => {
    const wrapper = mountShell()
    await flushPromises()

    const handle = wrapper.get('.shell__handle--rail')
    await handle.trigger('keydown', { key: 'ArrowRight' })
    await handle.trigger('keydown', { key: 'ArrowRight' })

    expect(cssVar(wrapper, '--rail-width')).toBe('296px')
    expect(localStorage.getItem('layout_rail_width')).toBe('296')
  })
})