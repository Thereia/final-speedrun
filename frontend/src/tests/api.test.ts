// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'
import {
  AxiosError,
  type AxiosResponse,
  type InternalAxiosRequestConfig,
} from 'axios'

import http, { ApiRequestError, AUTH_LOGOUT_EVENT } from '../api/index'

const UNAUTHORIZED_BODY = { code: 401, message: 'Token revoked', trace_id: 'trace-1' }

/** 不联网的 axios adapter：直接构造 401 响应，走真实响应拦截器。 */
function unauthorizedAdapter(config: InternalAxiosRequestConfig): Promise<AxiosResponse> {
  const response: AxiosResponse = {
    data: UNAUTHORIZED_BODY,
    status: 401,
    statusText: 'Unauthorized',
    headers: {},
    config,
  }
  return Promise.reject(
    new AxiosError('Request failed with status code 401', 'ERR_BAD_REQUEST', config, null, response),
  )
}

describe('api client 拦截器', () => {
  beforeEach(() => {
    localStorage.clear()
    // 401 现在会先尝试续期：把实例默认 adapter 也设成 401，
    // 让续期请求立刻失败（等价于 refresh_token 已过期），避免测试真的联网
    http.defaults.adapter = unauthorizedAdapter
  })

  it('请求自动携带 Authorization: Bearer <access_token>', async () => {
    localStorage.setItem('access_token', 'token-1')
    let seen: InternalAxiosRequestConfig | undefined

    await http.get('/documents/list', {
      adapter: async (config) => {
        seen = config
        return { data: {}, status: 200, statusText: 'OK', headers: {}, config }
      },
    })

    expect(seen?.headers.get('Authorization')).toBe('Bearer token-1')
  })

  it('401 时清空本地登录态并广播 auth:logout，错误文案取后端 message', async () => {
    localStorage.setItem('access_token', 'token-1')
    localStorage.setItem('refresh_token', 'refresh-1')
    localStorage.setItem('username', 'alice')
    const onLogout = vi.fn()
    window.addEventListener(AUTH_LOGOUT_EVENT, onLogout)

    const error = await http
      .get('/documents/list', { adapter: unauthorizedAdapter })
      .catch((e: unknown) => e)

    expect(error).toBeInstanceOf(ApiRequestError)
    expect((error as ApiRequestError).status).toBe(401)
    expect((error as ApiRequestError).message).toBe('Token revoked')
    expect(localStorage.getItem('access_token')).toBeNull()
    expect(localStorage.getItem('refresh_token')).toBeNull()
    expect(onLogout).toHaveBeenCalledTimes(1)

    window.removeEventListener(AUTH_LOGOUT_EVENT, onLogout)
  })

  it('登录接口自身 401 只报错，不广播登出（避免误清其他标签页的有效 token）', async () => {
    localStorage.setItem('access_token', 'stale-token')
    const onLogout = vi.fn()
    window.addEventListener(AUTH_LOGOUT_EVENT, onLogout)

    const error = await http
      .post('/auth/login', { username: 'alice', password: 'wrong' }, { adapter: unauthorizedAdapter })
      .catch((e: unknown) => e)

    expect(error).toBeInstanceOf(ApiRequestError)
    expect(onLogout).not.toHaveBeenCalled()
    expect(localStorage.getItem('access_token')).toBe('stale-token')

    window.removeEventListener(AUTH_LOGOUT_EVENT, onLogout)
  })
})
