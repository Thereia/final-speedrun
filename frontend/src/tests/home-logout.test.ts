// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'

/**
 * 登录后的顶栏：登出入口（清 token 回登录页）、不展示内部 session id。
 * 依赖的 API 模块整体替换，避免真的发请求。
 */
vi.mock('../api/notebooks', () => ({
  listNotebooks: vi.fn().mockResolvedValue([
    {
      notebook_id: 'nb-1',
      title: '操作系统复习',
      created_at: '2026-11-17T08:00:00Z',
      updated_at: '2026-11-17T09:00:00Z',
      last_message_at: null,
      file_count: 0,
      message_count: 0,
      is_pinned: false,
      is_archived: false,
    },
  ]),
  createNotebook: vi.fn(),
  getNotebook: vi.fn().mockResolvedValue({
    notebook_id: 'nb-1',
    title: '操作系统复习',
    created_at: '2026-11-17T08:00:00Z',
    files: [],
  }),
  updateNotebook: vi.fn(),
  deleteNotebook: vi.fn(),
}))
vi.mock('../api/chat', () => ({
  streamNotebookChat: vi.fn(),
  loadNotebookMessages: vi.fn().mockResolvedValue([]),
}))
vi.mock('../api/index', () => ({
  default: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
  AUTH_LOGOUT_EVENT: 'auth:logout',
  AUTH_TOKEN_REFRESHED_EVENT: 'auth:tokens-refreshed',
}))

import App from '../App.vue'
import ChatBox from '../components/ChatBox/index.vue'
import { useAuthStore } from '../stores/auth'
import { createRouter, createMemoryHistory } from 'vue-router'
import { routes } from '../router'

// App.vue 现在渲染 <router-view>，测试要装真路由表（memory history）
// 并把初始位置推到 '/'，否则工作台不会挂载。
async function mountApp() {
  const pinia = createPinia()
  setActivePinia(pinia)
  const router = createRouter({ history: createMemoryHistory(), routes })
  router.push('/')
  await router.isReady()
  return mount(App, { global: { plugins: [pinia, router] } })
}

describe('登录后的顶栏', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.clearAllMocks()
  })

  it('登录态下显示登出入口，点击后清掉 token 并回到登录页', async () => {
    localStorage.setItem('access_token', 'token-1')
    localStorage.setItem('refresh_token', 'refresh-1')
    localStorage.setItem('username', 'alice')
    localStorage.setItem('chat_session_id', 'stale-session')
    localStorage.setItem('notebook_active_id', 'nb-1')

    const wrapper = await mountApp()
    await flushPromises()
    const auth = useAuthStore()
    expect(auth.isLoggedIn).toBe(true)
    expect(wrapper.find('.login').exists()).toBe(false)

    const avatar = wrapper.find('.account__trigger')
    expect(avatar.exists()).toBe(true)
    await avatar.trigger('click')

    const logoutButton = wrapper.findAll('.account__item').find((button) => button.text() === '退出登录')
    expect(logoutButton).toBeTruthy()

    await logoutButton?.trigger('click')
    await flushPromises()

    expect(auth.isLoggedIn).toBe(false)
    expect(localStorage.getItem('access_token')).toBeNull()
    expect(localStorage.getItem('refresh_token')).toBeNull()
    expect(localStorage.getItem('username')).toBeNull()
    // 上一个用户的笔记本 ID 不能留给下一个用户续用
    expect(localStorage.getItem('chat_session_id')).toBeNull()
    // 工作区只剩一个键：登出必须清掉
    expect(localStorage.getItem('notebook_active_id')).toBeNull()

    // 回到登录页：表单与登录标签都在
    expect(wrapper.find('.login').exists()).toBe(true)
    expect(wrapper.find('.login__form').exists()).toBe(true)
  })

  it('对话区不展示原始 session id', () => {
    localStorage.setItem('access_token', 'token-1')
    localStorage.setItem('chat_session_id', 'f7cfa05d-1111-2222-3333-444455556666')

    const pinia = createPinia()
    setActivePinia(pinia)
    const wrapper = mount(ChatBox, { global: { plugins: [pinia] } })

    // 旧文案已全站换成「笔记本」；守卫用转义写，避免旧词重新混进界面
    expect(wrapper.text()).not.toContain('\u4f1a\u8bdd')
    expect(wrapper.text()).not.toContain('f7cfa05d')
    expect(wrapper.find('.chat-box__session').exists()).toBe(false)
  })
})
