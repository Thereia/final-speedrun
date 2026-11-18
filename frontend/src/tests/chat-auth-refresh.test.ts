// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { AxiosError, type AxiosResponse, type InternalAxiosRequestConfig } from 'axios'

import http, { AUTH_LOGOUT_EVENT } from '../api/index'
import { streamNotebookChat } from '../api/chat'

/**
 * 流式对话的 401 处理。
 *
 * 流式对话走原生 fetch + ReadableStream，不经过 axios 拦截器，
 * 所以续期要在这里单独接一次（但共用同一个 in-flight 刷新 Promise）。
 */

const OLD_TOKENS = { access_token: 'access-old', refresh_token: 'refresh-old' }
const NEW_TOKENS = { access_token: 'access-new', refresh_token: 'refresh-new' }
const NOTEBOOK_ID = 'nb-1'
const REQUEST = { message: '什么是矩阵的秩？', learning_path: 'C' as const }

const fetchMock = vi.fn()
const refreshCalls: string[] = []
const originalAdapter = http.defaults.adapter

/** 用实例默认 adapter 充当 /auth/refresh 的假后端 */
function serveRefresh(status: number, data?: unknown): void {
  http.defaults.adapter = async (config: InternalAxiosRequestConfig) => {
    refreshCalls.push(config.url ?? '')
    const response: AxiosResponse = {
      data: data ?? {},
      status,
      statusText: '',
      headers: {},
      config,
    }
    if (status >= 400) {
      throw new AxiosError(
        `Request failed with status code ${status}`,
        'ERR_BAD_REQUEST',
        config,
        null,
        response,
      )
    }
    return response
  }
}

function okStream(chunks: string[]): Response {
  const encoder = new TextEncoder()
  return {
    ok: true,
    status: 200,
    body: new ReadableStream<Uint8Array>({
      start(controller) {
        for (const chunk of chunks) {
          controller.enqueue(encoder.encode(chunk))
        }
        controller.close()
      },
    }),
  } as unknown as Response
}

function unauthorizedResponse(): Response {
  return {
    ok: false,
    status: 401,
    json: async () => ({ code: 401, message: 'Token expired' }),
  } as unknown as Response
}

beforeEach(() => {
  localStorage.clear()
  localStorage.setItem('access_token', OLD_TOKENS.access_token)
  localStorage.setItem('refresh_token', OLD_TOKENS.refresh_token)
  localStorage.setItem('username', 'alice')
  refreshCalls.length = 0
  fetchMock.mockReset()
  vi.stubGlobal('fetch', fetchMock)
})

afterEach(() => {
  http.defaults.adapter = originalAdapter
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('streamNotebookChat 的 401 续期', () => {
  it('流打开前 401 → 刷新 → 重试一次并正常收流', async () => {
    serveRefresh(200, NEW_TOKENS)
    fetchMock
      .mockResolvedValueOnce(unauthorizedResponse())
      .mockResolvedValueOnce(okStream(['data: {"type":"token","text":"好的"}\n\n']))
    const tokens: string[] = []

    await streamNotebookChat(NOTEBOOK_ID, REQUEST, { onToken: (text) => tokens.push(text) })

    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(refreshCalls).toEqual(['/auth/refresh'])
    const [, secondInit] = fetchMock.mock.calls[1] as [string, RequestInit]
    expect((secondInit.headers as Record<string, string>).Authorization).toBe(
      `Bearer ${NEW_TOKENS.access_token}`,
    )
    expect(tokens.join('')).toBe('好的')
    expect(localStorage.getItem('access_token')).toBe(NEW_TOKENS.access_token)
  })

  it('refresh 失败时清 token 并广播登出，流式请求不重试', async () => {
    serveRefresh(401, { code: 401, message: 'Invalid refresh token' })
    fetchMock.mockResolvedValue(unauthorizedResponse())
    const onLogout = vi.fn()
    window.addEventListener(AUTH_LOGOUT_EVENT, onLogout)

    await expect(streamNotebookChat(NOTEBOOK_ID, REQUEST, {})).rejects.toMatchObject({
      status: 401,
    })

    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(localStorage.getItem('access_token')).toBeNull()
    expect(localStorage.getItem('refresh_token')).toBeNull()
    expect(onLogout).toHaveBeenCalledTimes(1)

    window.removeEventListener(AUTH_LOGOUT_EVENT, onLogout)
  })

  it('没有 refresh_token 时不发刷新请求，直接登出', async () => {
    localStorage.removeItem('refresh_token')
    serveRefresh(200, NEW_TOKENS)
    fetchMock.mockResolvedValue(unauthorizedResponse())
    const onLogout = vi.fn()
    window.addEventListener(AUTH_LOGOUT_EVENT, onLogout)

    await expect(streamNotebookChat(NOTEBOOK_ID, REQUEST, {})).rejects.toMatchObject({
      status: 401,
    })

    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(refreshCalls).toEqual([])
    expect(onLogout).toHaveBeenCalledTimes(1)

    window.removeEventListener(AUTH_LOGOUT_EVENT, onLogout)
  })

  it('换票后仍然 401 视为登录态失效，不再继续重试', async () => {
    serveRefresh(200, NEW_TOKENS)
    fetchMock.mockResolvedValue(unauthorizedResponse())
    const onLogout = vi.fn()
    window.addEventListener(AUTH_LOGOUT_EVENT, onLogout)

    await expect(streamNotebookChat(NOTEBOOK_ID, REQUEST, {})).rejects.toMatchObject({
      status: 401,
    })

    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(onLogout).toHaveBeenCalledTimes(1)

    window.removeEventListener(AUTH_LOGOUT_EVENT, onLogout)
  })

  it('流已打开后读取失败不重试（重放等于重复计费）', async () => {
    serveRefresh(200, NEW_TOKENS)
    fetchMock.mockResolvedValue({
      ok: true,
      status: 200,
      body: new ReadableStream<Uint8Array>({
        start(controller) {
          controller.error(new Error('network down'))
        },
      }),
    } as unknown as Response)

    await expect(streamNotebookChat(NOTEBOOK_ID, REQUEST, {})).rejects.toThrow('network down')

    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(refreshCalls).toEqual([])
  })
})
