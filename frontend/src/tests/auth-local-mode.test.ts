// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

/**
 * 本地形态：后端说「不要登录」，前端直接进工作台。
 *
 * 判据只来自 `/api/runtime`，前端不自己判断库类型——两处各判一次迟早不同步。
 */
const getMock = vi.hoisted(() => vi.fn())
vi.mock('../api/index', () => ({
  default: { get: getMock, post: vi.fn(), delete: vi.fn() },
  AUTH_LOGOUT_EVENT: 'auth:logout',
  AUTH_TOKEN_REFRESHED_EVENT: 'auth:tokens-refreshed',
}))

import { useAuthStore } from '../stores/auth'

describe('auth store 的运行形态', () => {
  beforeEach(() => {
    localStorage.clear()
    getMock.mockReset()
    setActivePinia(createPinia())
  })

  it('后端说不要登录时，没有 token 也算已登录', async () => {
    getMock.mockResolvedValue({ data: { auth_enabled: false, username: 'local' } })
    const auth = useAuthStore()

    await auth.loadRuntime()

    expect(auth.localMode).toBe(true)
    expect(auth.isLoggedIn).toBe(true)
    expect(auth.username).toBe('local')
  })

  it('线上形态仍然要 token', async () => {
    getMock.mockResolvedValue({ data: { auth_enabled: true, username: null } })
    const auth = useAuthStore()

    await auth.loadRuntime()

    expect(auth.localMode).toBe(false)
    expect(auth.isLoggedIn).toBe(false)
  })

  it('问不到就按要登录处理（fail closed）', async () => {
    getMock.mockRejectedValue(new Error('network down'))
    const auth = useAuthStore()

    await auth.loadRuntime()

    expect(auth.localMode).toBe(false)
    expect(auth.isLoggedIn).toBe(false)
    // 问完了（失败也算问完），界面不能一直空着
    expect(auth.isReady).toBe(true)
  })
})
