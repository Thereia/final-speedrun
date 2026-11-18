// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { AxiosError, type AxiosResponse, type InternalAxiosRequestConfig } from 'axios'

import http, {
  ApiRequestError,
  AUTH_LOGOUT_EVENT,
  AUTH_TOKEN_REFRESHED_EVENT,
} from '../api/index'

/**
 * 401 自动续期（axios 链路）。
 *
 * 场景来源：access_token 15 分钟就过期，而 /auth/refresh 一直没人调用，
 * 用户登录 15 分钟后必被踢回登录页。这里用「实例默认 adapter」当假后端，
 * 让续期请求和重放请求都走同一条可控路径，不碰真实网络。
 */

const OLD_TOKENS = { access_token: 'access-old', refresh_token: 'refresh-old' }
const NEW_TOKENS = {
  access_token: 'access-new',
  refresh_token: 'refresh-new',
  token_type: 'bearer',
}

interface RecordedCall {
  url: string
  authorization: string
  body: unknown
}

type Reply = { status: number; data?: unknown }

/** 假后端：按「URL + Authorization」决定返回，并记录每次请求长什么样 */
function fakeBackend(handler: (call: RecordedCall) => Reply | Promise<Reply>): RecordedCall[] {
  const calls: RecordedCall[] = []

  http.defaults.adapter = async (config: InternalAxiosRequestConfig) => {
    const call: RecordedCall = {
      url: config.url ?? '',
      authorization: String(config.headers.get('Authorization') ?? ''),
      body: typeof config.data === 'string' ? JSON.parse(config.data) : config.data,
    }
    calls.push(call)

    const reply = await handler(call)
    const response: AxiosResponse = {
      data: reply.data ?? {},
      status: reply.status,
      statusText: '',
      headers: {},
      config,
    }
    if (reply.status >= 400) {
      throw new AxiosError(
        `Request failed with status code ${reply.status}`,
        'ERR_BAD_REQUEST',
        config,
        null,
        response,
      )
    }
    return response
  }

  return calls
}

function urlsOf(calls: RecordedCall[]): string[] {
  return calls.map((call) => call.url)
}

function countUrl(calls: RecordedCall[], url: string): number {
  return calls.filter((call) => call.url === url).length
}

/** 「没带新票」的请求一律 401，「带了新票」的请求成功 */
function expiredUnlessFresh(call: RecordedCall): Reply {
  if (call.url === '/auth/refresh') {
    return { status: 200, data: NEW_TOKENS }
  }
  if (call.authorization === `Bearer ${NEW_TOKENS.access_token}`) {
    return { status: 200, data: { url: call.url } }
  }
  return { status: 401, data: { code: 401, message: 'Token expired' } }
}

const originalAdapter = http.defaults.adapter

beforeEach(() => {
  localStorage.clear()
  localStorage.setItem('access_token', OLD_TOKENS.access_token)
  localStorage.setItem('refresh_token', OLD_TOKENS.refresh_token)
  localStorage.setItem('username', 'alice')
})

afterEach(() => {
  http.defaults.adapter = originalAdapter
  vi.restoreAllMocks()
})

describe('401 自动续期', () => {
  it('401 → 用 refresh_token 换票 → 重试原请求，成功后更新两个 token', async () => {
    const calls = fakeBackend(expiredUnlessFresh)
    const onLogout = vi.fn()
    const onRefreshed = vi.fn()
    window.addEventListener(AUTH_LOGOUT_EVENT, onLogout)
    window.addEventListener(AUTH_TOKEN_REFRESHED_EVENT, onRefreshed)

    await expect(http.get('/documents/list')).resolves.toMatchObject({
      data: { url: '/documents/list' },
    })

    expect(urlsOf(calls)).toEqual(['/documents/list', '/auth/refresh', '/documents/list'])
    // 刷新带的是 refresh_token，重放带的是新 access_token
    expect(calls[1].body).toEqual({ refresh_token: OLD_TOKENS.refresh_token })
    expect(calls[2].authorization).toBe(`Bearer ${NEW_TOKENS.access_token}`)

    expect(localStorage.getItem('access_token')).toBe(NEW_TOKENS.access_token)
    expect(localStorage.getItem('refresh_token')).toBe(NEW_TOKENS.refresh_token)
    expect(onLogout).not.toHaveBeenCalled()
    // 续期成功要广播，store 才能把响应式状态同步成新 token
    expect(onRefreshed).toHaveBeenCalledTimes(1)
    expect((onRefreshed.mock.calls[0][0] as CustomEvent).detail).toMatchObject(NEW_TOKENS)

    window.removeEventListener(AUTH_LOGOUT_EVENT, onLogout)
    window.removeEventListener(AUTH_TOKEN_REFRESHED_EVENT, onRefreshed)
  })

  it('refresh 被拒时清 token 并广播登出，原请求以 401 失败', async () => {
    const calls = fakeBackend((call) =>
      call.url === '/auth/refresh'
        ? { status: 401, data: { code: 401, message: 'Invalid refresh token' } }
        : { status: 401, data: { code: 401, message: 'Token expired' } },
    )
    const onLogout = vi.fn()
    window.addEventListener(AUTH_LOGOUT_EVENT, onLogout)

    const error = await http.get('/documents/list').catch((e: unknown) => e)

    expect(error).toBeInstanceOf(ApiRequestError)
    expect((error as ApiRequestError).status).toBe(401)
    // 刷新接口自己 401 不能再触发一次刷新，否则就是死循环
    expect(countUrl(calls, '/auth/refresh')).toBe(1)
    // 没换到票就不该重放原请求
    expect(countUrl(calls, '/documents/list')).toBe(1)
    expect(localStorage.getItem('access_token')).toBeNull()
    expect(localStorage.getItem('refresh_token')).toBeNull()
    expect(onLogout).toHaveBeenCalledTimes(1)

    window.removeEventListener(AUTH_LOGOUT_EVENT, onLogout)
  })

  it('没有 refresh_token 时不发刷新请求，直接登出', async () => {
    localStorage.removeItem('refresh_token')
    const calls = fakeBackend(() => ({ status: 401, data: { message: 'Token expired' } }))
    const onLogout = vi.fn()
    window.addEventListener(AUTH_LOGOUT_EVENT, onLogout)

    await expect(http.get('/documents/list')).rejects.toMatchObject({ status: 401 })

    expect(urlsOf(calls)).toEqual(['/documents/list'])
    expect(onLogout).toHaveBeenCalledTimes(1)
    expect(localStorage.getItem('access_token')).toBeNull()

    window.removeEventListener(AUTH_LOGOUT_EVENT, onLogout)
  })

  it('重放后仍 401 不再刷新，直接登出（每个请求最多重试一次）', async () => {
    const calls = fakeBackend((call) =>
      call.url === '/auth/refresh'
        ? { status: 200, data: NEW_TOKENS }
        : { status: 401, data: { message: 'Token revoked' } },
    )
    const onLogout = vi.fn()
    window.addEventListener(AUTH_LOGOUT_EVENT, onLogout)

    await expect(http.get('/documents/list')).rejects.toMatchObject({ status: 401 })

    expect(countUrl(calls, '/documents/list')).toBe(2)
    expect(countUrl(calls, '/auth/refresh')).toBe(1)
    expect(onLogout).toHaveBeenCalledTimes(1)
    expect(localStorage.getItem('access_token')).toBeNull()

    window.removeEventListener(AUTH_LOGOUT_EVENT, onLogout)
  })

  it('并发 401 只发一次刷新请求，两个请求都拿到结果', async () => {
    let releaseRefresh = (): void => {}
    const refreshGate = new Promise<void>((resolve) => {
      releaseRefresh = resolve
    })
    const calls = fakeBackend(async (call) => {
      if (call.url === '/auth/refresh') {
        await refreshGate
        return { status: 200, data: NEW_TOKENS }
      }
      return expiredUnlessFresh(call)
    })

    const first = http.get('/documents/a')
    const second = http.get('/documents/b')

    // 等两边的 401 都到齐，并让 refresh 先挂在网关上，再放行：
    // 若是两个独立刷新，这里会看到两次 /auth/refresh，测试即失败
    await vi.waitFor(() => expect(countUrl(calls, '/documents/a')).toBe(1))
    await vi.waitFor(() => expect(countUrl(calls, '/documents/b')).toBe(1))
    await vi.waitFor(() => expect(countUrl(calls, '/auth/refresh')).toBe(1))
    await new Promise((resolve) => setTimeout(resolve, 0))
    releaseRefresh()

    await expect(Promise.all([first, second])).resolves.toMatchObject([
      { data: { url: '/documents/a' } },
      { data: { url: '/documents/b' } },
    ])

    expect(countUrl(calls, '/auth/refresh')).toBe(1)
    expect(countUrl(calls, '/documents/a')).toBe(2)
    expect(countUrl(calls, '/documents/b')).toBe(2)
  })

  it('登录接口 401 不续期也不登出（密码错不等于登录态失效）', async () => {
    const calls = fakeBackend(() => ({
      status: 401,
      data: { code: 401, message: '用户名或密码错误' },
    }))
    const onLogout = vi.fn()
    window.addEventListener(AUTH_LOGOUT_EVENT, onLogout)

    await expect(
      http.post('/auth/login', { username: 'alice', password: 'wrong' }),
    ).rejects.toMatchObject({ status: 401 })

    expect(urlsOf(calls)).toEqual(['/auth/login'])
    expect(onLogout).not.toHaveBeenCalled()
    expect(localStorage.getItem('access_token')).toBe(OLD_TOKENS.access_token)

    window.removeEventListener(AUTH_LOGOUT_EVENT, onLogout)
  })
})
