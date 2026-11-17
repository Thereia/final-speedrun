import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiRequestError } from '../api/index'
import { streamChat } from '../api/chatStream'

/**
 * SSE 解析层测试（node 环境）：用假的 fetch 返回 ReadableStream，
 * 验证跨 chunk 边界切帧、CRLF、事件回调与流打开前的错误。
 */

function streamOf(chunks: string[]): ReadableStream<Uint8Array> {
  const encoder = new TextEncoder()
  return new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(encoder.encode(chunk))
      }
      controller.close()
    },
  })
}

function okResponse(chunks: string[]): Response {
  return {
    ok: true,
    status: 200,
    body: streamOf(chunks),
  } as unknown as Response
}

const REQUEST = { message: '什么是矩阵？', learning_path: 'C' as const }

const fetchMock = vi.fn()

beforeEach(() => {
  fetchMock.mockReset()
  vi.stubGlobal('fetch', fetchMock)
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('streamChat（fetch + ReadableStream）', () => {
  it('按空行切帧，token 跨 chunk 也能拼出完整句子', async () => {
    // 故意在帧中间、JSON 字符串中间、以及 \r\n 处断开
    fetchMock.mockResolvedValue(
      okResponse([
        'data: {"type":"stage","stage":"retrieve","label":"检索文档"}\n\n',
        'data: {"type":"token","text":"矩',
        '阵"}\n\ndata: {"type":"token","text":"是"}',
        '\n\n',
      ]),
    )

    const tokens: string[] = []
    const stages: Array<{ id: string; label: string }> = []

    await streamChat(REQUEST, {
      onStage: (stage, label) => stages.push({ id: stage, label }),
      onToken: (text) => tokens.push(text),
    })

    expect(stages).toEqual([{ id: 'retrieve', label: '检索文档' }])
    expect(tokens.join('')).toBe('矩阵是')
  })

  it('sources / done / error 帧派发到对应回调', async () => {
    const sources = [
      { doc_title: '线性代数.pdf', chunk_index: 2, score: 0.8231, content: '矩阵的秩…' },
    ]
    fetchMock.mockResolvedValue(
      okResponse([
        `data: ${JSON.stringify({ type: 'sources', sources })}\r\n\r\n`,
        `data: ${JSON.stringify({
          type: 'done',
          session_id: 'sess-1',
          knowledge_points: ['矩阵的秩'],
          selected_tools: ['web_search'],
        })}\r\n\r\n`,
      ]),
    )

    const onSources = vi.fn()
    const onDone = vi.fn()

    await streamChat(REQUEST, { onSources, onDone })

    expect(onSources).toHaveBeenCalledWith(sources)
    expect(onDone).toHaveBeenCalledWith({
      session_id: 'sess-1',
      knowledge_points: ['矩阵的秩'],
      selected_tools: ['web_search'],
    })
  })

  it('error 帧把后端文案交给 onError，而不是抛异常', async () => {
    fetchMock.mockResolvedValue(
      okResponse(['data: {"type":"error","message":"对话失败: 模型超时"}\n\n']),
    )

    const onError = vi.fn()
    await streamChat(REQUEST, { onError })

    expect(onError).toHaveBeenCalledWith('对话失败: 模型超时')
  })

  it('忽略损坏帧与 SSE 注释，不影响后续帧', async () => {
    fetchMock.mockResolvedValue(
      okResponse([
        ': keep-alive\n\n',
        'data: {not-json}\n\n',
        'data: {"type":"token","text":"好"}\n\n',
        'data: {"type":"unknown","x":1}\n\n',
        'data: {"type":"token","text":"的"}\n\n',
      ]),
    )

    const tokens: string[] = []
    await streamChat(REQUEST, { onToken: (text) => tokens.push(text) })

    expect(tokens.join('')).toBe('好的')
  })

  it('流打开前的 500 抛出 ApiRequestError，文案取后端 message', async () => {
    fetchMock.mockResolvedValue({
      ok: false,
      status: 500,
      json: async () => ({ code: 500, message: '对话失败: boom', trace_id: 't-1' }),
    } as unknown as Response)

    const error = await streamChat(REQUEST, {}).catch((e: unknown) => e)

    expect(error).toBeInstanceOf(ApiRequestError)
    expect((error as ApiRequestError).status).toBe(500)
    expect((error as ApiRequestError).message).toBe('对话失败: boom')
  })

  it('401 清掉本地登录态（与 axios 拦截器一致）', async () => {
    const storage = new Map<string, string>([
      ['access_token', 't-1'],
      ['refresh_token', 'r-1'],
      ['username', 'alice'],
    ])
    vi.stubGlobal('localStorage', {
      getItem: (key: string) => storage.get(key) ?? null,
      setItem: (key: string, value: string) => storage.set(key, value),
      removeItem: (key: string) => storage.delete(key),
    })
    fetchMock.mockResolvedValue({
      ok: false,
      status: 401,
      json: async () => ({ code: 401, message: 'Token expired' }),
    } as unknown as Response)

    await expect(streamChat(REQUEST, {})).rejects.toMatchObject({ status: 401 })

    expect(storage.has('access_token')).toBe(false)
    expect(storage.has('refresh_token')).toBe(false)
    expect(storage.has('username')).toBe(false)
  })

  it('请求带 JWT 与 Accept: text/event-stream', async () => {
    const storage = new Map<string, string>([['access_token', 't-1']])
    vi.stubGlobal('localStorage', {
      getItem: (key: string) => storage.get(key) ?? null,
      removeItem: (key: string) => storage.delete(key),
    })
    fetchMock.mockResolvedValue(okResponse([]))

    await streamChat(REQUEST, {})

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit]
    expect(url).toBe('/api/chat/stream')
    expect(init.method).toBe('POST')
    expect((init.headers as Record<string, string>).Authorization).toBe('Bearer t-1')
    expect((init.headers as Record<string, string>).Accept).toBe('text/event-stream')
    expect(JSON.parse(String(init.body))).toEqual(REQUEST)
  })

  it('用户取消时以 AbortError 拒绝，交给调用方区分「取消」与「失败」', async () => {
    fetchMock.mockImplementation(
      (_url: string, init: RequestInit) =>
        new Promise((_resolve, reject) => {
          init.signal?.addEventListener('abort', () => {
            const error = new Error('The operation was aborted.')
            error.name = 'AbortError'
            reject(error)
          })
        }),
    )

    const controller = new AbortController()
    const pending = streamChat({ ...REQUEST, signal: controller.signal }, {})
    controller.abort()

    await expect(pending).rejects.toMatchObject({ name: 'AbortError' })
  })
})
