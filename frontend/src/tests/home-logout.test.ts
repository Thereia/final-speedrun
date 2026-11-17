// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'

/**
 * 子组件全部 stub 掉，只关心顶栏：登出入口、学习路径标签。
 * 依赖的 API 模块整体替换，避免真的发请求。
 */
vi.mock('../api/documents', () => ({
  listDocuments: vi.fn().mockResolvedValue({ documents: [], total: 0 }),
  uploadDocument: vi.fn(),
  deleteDocument: vi.fn(),
  searchDocuments: vi.fn(),
}))
vi.mock('../api/index', () => ({
  default: { get: vi.fn(), post: vi.fn(), delete: vi.fn() },
  AUTH_LOGOUT_EVENT: 'auth:logout',
}))

import App from '../App.vue'
import ChatBox from '../components/ChatBox/index.vue'
import { useAuthStore } from '../stores/auth'

function mountApp() {
  const pinia = createPinia()
  setActivePinia(pinia)
  return mount(App, {
    global: {
      plugins: [pinia],
      stubs: { ChatBox: true, DocumentPanel: true },
    },
  })
}

describe('顶栏交互', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.clearAllMocks()
  })

  it('登录态下显示登出入口，点击后清掉 token 并回到登录页', async () => {
    localStorage.setItem('access_token', 'token-1')
    localStorage.setItem('refresh_token', 'refresh-1')
    localStorage.setItem('username', 'alice')
    localStorage.setItem('chat_session_id', 'stale-session')

    const wrapper = mountApp()
    const auth = useAuthStore()
    expect(auth.isLoggedIn).toBe(true)
    expect(wrapper.find('.login').exists()).toBe(false)

    const logoutButton = wrapper.findAll('button').find((button) => button.text() === '退出')
    expect(logoutButton).toBeTruthy()

    await logoutButton?.trigger('click')
    await flushPromises()

    expect(auth.isLoggedIn).toBe(false)
    expect(localStorage.getItem('access_token')).toBeNull()
    expect(localStorage.getItem('refresh_token')).toBeNull()
    expect(localStorage.getItem('username')).toBeNull()
    // 上一个用户的会话 ID 不能留给下一个用户续用
    expect(localStorage.getItem('chat_session_id')).toBeNull()

    // 回到登录页：表单与登录标签都在
    expect(wrapper.find('.login').exists()).toBe(true)
    expect(wrapper.find('.login__form').exists()).toBe(true)
  })

  it('学习路径按钮始终带文字标签（窄屏也不只留 emoji）', () => {
    localStorage.setItem('access_token', 'token-1')

    const wrapper = mountApp()

    const labels = wrapper.findAll('.path-toggle__label').map((node) => node.text())
    expect(labels).toEqual(['日常解释', '深度理解', '考试专注'])
  })

  it('顶栏不再展示原始 session id', () => {
    localStorage.setItem('access_token', 'token-1')
    localStorage.setItem('chat_session_id', 'f7cfa05d-1111-2222-3333-444455556666')

    const pinia = createPinia()
    setActivePinia(pinia)
    // ChatBox 不在 App 里 stub，直接挂载以覆盖它自己的 header
    const wrapper = mount(ChatBox, { global: { plugins: [pinia] } })

    expect(wrapper.text()).not.toContain('会话')
    expect(wrapper.text()).not.toContain('f7cfa05d')
    expect(wrapper.find('.chat-box__session').exists()).toBe(false)
  })
})
