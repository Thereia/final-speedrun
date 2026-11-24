// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

/**
 * auth store 只依赖 apiClient.post，这里整模块替换掉，
 * 避免测试真的发请求，也避免 axios 适配器依赖浏览器网络。
 */
const postMock = vi.hoisted(() => vi.fn())
vi.mock('../api/index', () => ({
  default: { post: postMock },
  // store 监听的两个事件名来自 api 模块，mock 里要一并给出
  AUTH_LOGOUT_EVENT: 'auth:logout',
  AUTH_TOKEN_REFRESHED_EVENT: 'auth:tokens-refreshed',
}))

import { useAuthStore } from '../stores/auth'

const TOKENS = {
  access_token: 'access-token-1',
  refresh_token: 'refresh-token-1',
  token_type: 'bearer',
}

describe('auth store', () => {
  beforeEach(() => {
    localStorage.clear()
    postMock.mockReset()
    setActivePinia(createPinia())
  })

  it('localStorage 为空时初始状态未登录', () => {
    const auth = useAuthStore()

    expect(auth.isLoggedIn).toBe(false)
    expect(auth.accessToken).toBeNull()
    expect(auth.username).toBeNull()
  })

  it('login() 成功后 isLoggedIn = true，token 落 localStorage', async () => {
    postMock.mockResolvedValue({ data: TOKENS })
    const auth = useAuthStore()

    await auth.login('alice', 'password123')

    expect(postMock).toHaveBeenCalledWith('/auth/login', {
      username: 'alice',
      password: 'password123',
    })
    expect(auth.isLoggedIn).toBe(true)
    expect(auth.accessToken).toBe(TOKENS.access_token)
    expect(auth.username).toBe('alice')
    expect(localStorage.getItem('access_token')).toBe(TOKENS.access_token)
    expect(localStorage.getItem('refresh_token')).toBe(TOKENS.refresh_token)
    expect(localStorage.getItem('username')).toBe('alice')
  })

  it('register() 行为与 login 一致，直接进入登录态', async () => {
    postMock.mockResolvedValue({ data: TOKENS })
    const auth = useAuthStore()

    await auth.register('bob', 'password123')

    expect(postMock).toHaveBeenCalledWith('/auth/register', {
      username: 'bob',
      password: 'password123',
    })
    expect(auth.isLoggedIn).toBe(true)
    expect(localStorage.getItem('access_token')).toBe(TOKENS.access_token)
  })

  it('登录失败时保持未登录且不写 localStorage', async () => {
    postMock.mockRejectedValue(new Error('用户名或密码错误'))
    const auth = useAuthStore()

    await expect(auth.login('alice', 'wrong-password')).rejects.toThrow('用户名或密码错误')

    expect(auth.isLoggedIn).toBe(false)
    expect(localStorage.getItem('access_token')).toBeNull()
  })

  it('logout() 后 isLoggedIn = false，localStorage 清空', () => {
    localStorage.setItem('access_token', TOKENS.access_token)
    localStorage.setItem('refresh_token', TOKENS.refresh_token)
    localStorage.setItem('username', 'alice')
    localStorage.setItem('chat_session_id', 'session-of-alice')
    setActivePinia(createPinia())
    const auth = useAuthStore()
    expect(auth.isLoggedIn).toBe(true)

    auth.logout()

    expect(auth.isLoggedIn).toBe(false)
    expect(auth.username).toBeNull()
    expect(localStorage.getItem('access_token')).toBeNull()
    expect(localStorage.getItem('refresh_token')).toBeNull()
    expect(localStorage.getItem('username')).toBeNull()
    // 上一个用户的笔记本 ID 也不能留下来
    expect(localStorage.getItem('chat_session_id')).toBeNull()
  })

  it('收到 axios 拦截器的 auth:logout 事件时自动登出', () => {
    localStorage.setItem('access_token', TOKENS.access_token)
    localStorage.setItem('username', 'alice')
    setActivePinia(createPinia())
    const auth = useAuthStore()
    expect(auth.isLoggedIn).toBe(true)

    window.dispatchEvent(new CustomEvent('auth:logout'))

    expect(auth.isLoggedIn).toBe(false)
    expect(localStorage.getItem('access_token')).toBeNull()
  })

  it('收到拦截器续期成功的事件时把 accessToken 同步成新 token', () => {
    localStorage.setItem('access_token', 'old-token')
    localStorage.setItem('username', 'alice')
    setActivePinia(createPinia())
    const auth = useAuthStore()
    expect(auth.accessToken).toBe('old-token')

    window.dispatchEvent(
      new CustomEvent('auth:tokens-refreshed', {
        detail: { access_token: 'new-token', refresh_token: 'new-refresh' },
      }),
    )

    // 续期只换 token 不换人：登录态保持，token 换成新的
    expect(auth.accessToken).toBe('new-token')
    expect(auth.isLoggedIn).toBe(true)
  })

  it('刷新页面后从 localStorage 恢复登录态', () => {
    localStorage.setItem('access_token', TOKENS.access_token)
    localStorage.setItem('username', 'alice')
    setActivePinia(createPinia())

    const auth = useAuthStore()

    expect(auth.isLoggedIn).toBe(true)
    expect(auth.username).toBe('alice')
  })
})
