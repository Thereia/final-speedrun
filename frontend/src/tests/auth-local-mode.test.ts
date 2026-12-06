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

  it('问不到时标记失败，而不是判定「要登录」', async () => {
    // 网络层失败：axios 报错但没有响应码
    getMock.mockRejectedValue(Object.assign(new Error('network down'), { isAxiosError: true }))
    const auth = useAuthStore()

    await auth.loadRuntime()

    expect(auth.localMode).toBe(false)
    expect(auth.isLoggedIn).toBe(false)
    // 关键：失败与「需要登录」是两件事，界面要显示「连不上后端 / 重试」
    expect(auth.runtimeFailed).toBe(true)
    expect(auth.isReady).toBe(true)
  })

  it('被限流一次后重试成功，不该掉回登录页', async () => {
    getMock
      .mockRejectedValueOnce(Object.assign(new Error('请求过于频繁'), { status: 429 }))
      .mockResolvedValueOnce({ data: { auth_enabled: false, username: 'local' } })
    const auth = useAuthStore()

    await auth.loadRuntime()

    expect(auth.runtimeFailed).toBe(false)
    expect(auth.isLoggedIn).toBe(true)
    expect(getMock).toHaveBeenCalledTimes(2)
  })
})
