import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { AxiosError, type AxiosResponse, type InternalAxiosRequestConfig } from 'axios'

import http, { ApiRequestError } from '../api/index'
import {
  listConversations,
  loadConversationMessages,
  streamNotebookChat,
} from '../api/chat'

/**
 * 对话 API 测试（node 环境）：
 * - SSE 解析用假 fetch 返回 ReadableStream，验证跨 chunk 切帧与事件回调
 * - 会话/历史消息走 axios 实例，spy http.get 验证路径与解包
 */

// 流式接口打开前 401 会触发续期（走 axios）。默认让续期请求也立刻 401，
// 等价于 refresh_token 已过期，避免这些用例真的发网络请求
http.defaults.adapter = async (config: InternalAxiosRequestConfig) => {
  const response: AxiosResponse = {
    data: { code: 401, message: 'Invalid refresh token' },
    status: 401,
    statusText: 'Unauthorized',
    headers: {},
    config,
  }
  throw new AxiosError('Request failed with status code 401', 'ERR_BAD_REQUEST', config, null, response)
}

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

const NOTEBOOK_ID = 'nb-1'
const REQUEST = {
  message: '什么是矩阵的秩？',
  learning_path: 'C' as const,
  conversation_id: 'conv-1',
}

const fetchMock = vi.fn()

beforeEach(() => {
  fetchMock.mockReset()
  vi.stubGlobal('fetch', fetchMock)
  vi.restoreAllMocks()
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('streamNotebookChat（fetch + ReadableStream）', () => {
  it('请求打到笔记本内的 chat/stream，且带上 conversation_id', async () => {
    fetchMock.mockResolvedValue(okResponse([]))

    await streamNotebookChat(NOTEBOOK_ID, REQUEST, {})

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit]
    expect(url).toBe('/api/notebooks/nb-1/chat/stream')
    expect(init.method).toBe('POST')
    expect(JSON.parse(String(init.body))).toEqual(REQUEST)
  })

  it('按空行切帧，token 跨 chunk 也能拼出完整句子', async () => {
    fetchMock.mockResolvedValue(
      okResponse([
        'data: {"type":"stage","stage":"retrieve","label":"检索文档"}\n\n',
        'data: {"type":"token","text":"矩',
        '阵"}\n\ndata: {"type":"token","text":"的秩"}',
        '\n\n',
      ]),
    )

    const tokens: string[] = []
    const stages: Array<{ id: string; label: string }> = []

    await streamNotebookChat(NOTEBOOK_ID, REQUEST, {
      onStage: (stage, label) => stages.push({ id: stage, label }),
      onToken: (text) => tokens.push(text),
    })

    expect(stages).toEqual([{ id: 'retrieve', label: '检索文档' }])
    expect(tokens.join('')).toBe('矩阵的秩')
  })

  it('sources / done / error 帧派发到对应回调（done 用 conversation_id）', async () => {
    const sources = [
      { doc_title: '线性代数.pdf', chunk_index: 2, score: 0.8231, content: '矩阵的秩…' },
    ]
    fetchMock.mockResolvedValue(
      okResponse([
        `data: ${JSON.stringify({ type: 'sources', sources })}\r\n\r\n`,
        `data: ${JSON.stringify({
          type: 'done',
          conversation_id: 'conv-9',
          knowledge_points: ['矩阵的秩'],
          selected_tools: ['web_search'],
        })}\r\n\r\n`,
      ]),
    )

    const onSources = vi.fn()
    const onDone = vi.fn()

    await streamNotebookChat(NOTEBOOK_ID, REQUEST, { onSources, onDone })

    expect(onSources).toHaveBeenCalledWith(sources)
    expect(onDone).toHaveBeenCalledWith({
      conversation_id: 'conv-9',
      knowledge_points: ['矩阵的秩'],
      selected_tools: ['web_search'],
      invalid_citations: [],
    })
  })

  it('error 帧把后端文案交给 onError，而不是抛异常', async () => {
    fetchMock.mockResolvedValue(
      okResponse(['data: {"type":"error","message":"对话失败: 模型超时"}\n\n']),
    )

    const onError = vi.fn()
    await streamNotebookChat(NOTEBOOK_ID, REQUEST, { onError })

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
    await streamNotebookChat(NOTEBOOK_ID, REQUEST, { onToken: (text) => tokens.push(text) })

    expect(tokens.join('')).toBe('好的')
  })

  it('流打开前的 404 抛出 ApiRequestError，文案取后端 message', async () => {
    fetchMock.mockResolvedValue({
      ok: false,
      status: 404,
      json: async () => ({ code: 404, message: '笔记本不存在', trace_id: 't-1' }),
    } as unknown as Response)

    const error = await streamNotebookChat(NOTEBOOK_ID, REQUEST, {}).catch((e: unknown) => e)

    expect(error).toBeInstanceOf(ApiRequestError)
    expect((error as ApiRequestError).status).toBe(404)
    expect((error as ApiRequestError).message).toBe('笔记本不存在')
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

    await expect(streamNotebookChat(NOTEBOOK_ID, REQUEST, {})).rejects.toMatchObject({
      status: 401,
    })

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

    await streamNotebookChat(NOTEBOOK_ID, REQUEST, {})

    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit]
    expect((init.headers as Record<string, string>).Authorization).toBe('Bearer t-1')
    expect((init.headers as Record<string, string>).Accept).toBe('text/event-stream')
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
    const pending = streamNotebookChat(
      NOTEBOOK_ID,
      { ...REQUEST, signal: controller.signal },
      {},
    )
    controller.abort()

    await expect(pending).rejects.toMatchObject({ name: 'AbortError' })
  })
})

describe('会话与历史消息接口', () => {
  it('listConversations 走 GET /notebooks/{id}/conversations 并解包', async () => {
    const conversations = [
      {
        conversation_id: 'conv-1',
        title: '矩阵的秩',
        created_at: '2026-11-17T08:00:00Z',
        last_message_at: '2026-11-17T08:05:00Z',
        message_count: 4,
        is_pinned: false,
      },
    ]
    const getSpy = vi.spyOn(http, 'get').mockResolvedValue({ data: { conversations } })

    await expect(listConversations(NOTEBOOK_ID)).resolves.toEqual(conversations)
    expect(getSpy).toHaveBeenCalledWith('/notebooks/nb-1/conversations')
  })

  it('loadConversationMessages 走 .../messages 并解包', async () => {
    const messages = [
      { role: 'user', content: '问', created_at: '2026-11-17T08:00:00Z', sources: null },
      {
        role: 'assistant',
        content: '答',
        created_at: '2026-11-17T08:01:00Z',
        sources: [
          { doc_title: '线性代数.pdf', chunk_index: 0, score: 0.8, content: '矩阵…' },
        ],
      },
    ]
    const getSpy = vi.spyOn(http, 'get').mockResolvedValue({ data: { messages } })

    await expect(loadConversationMessages(NOTEBOOK_ID, 'conv-1')).resolves.toEqual(messages)
    expect(getSpy).toHaveBeenCalledWith('/notebooks/nb-1/conversations/conv-1/messages')
  })

  it('序号有缺口时回调 onIncomplete（帧丢了，可能少一句）', async () => {
    fetchMock.mockResolvedValue(
      okResponse([
        'data: {"type":"token","text":"前","seq":1}\n\n',
        'data: {"type":"token","text":"后","seq":3}\n\n',
        `data: ${JSON.stringify({
          type: 'done',
          conversation_id: 'conv-1',
          knowledge_points: [],
          selected_tools: [],
          seq: 4,
          last_seq: 4,
        })}\n\n`,
      ]),
    )

    const onIncomplete = vi.fn()
    await streamNotebookChat(NOTEBOOK_ID, REQUEST, { onIncomplete })

    expect(onIncomplete).toHaveBeenCalledTimes(1)
  })

  it('序号连续且 done.last_seq 对得上时不报不完整', async () => {
    fetchMock.mockResolvedValue(
      okResponse([
        'data: {"type":"token","text":"一","seq":1}\n\n',
        'data: {"type":"token","text":"二","seq":2}\n\n',
        `data: ${JSON.stringify({
          type: 'done',
          conversation_id: 'conv-1',
          knowledge_points: [],
          selected_tools: [],
          seq: 3,
          last_seq: 3,
        })}\n\n`,
      ]),
    )

    const onIncomplete = vi.fn()
    await streamNotebookChat(NOTEBOOK_ID, REQUEST, { onIncomplete })

    expect(onIncomplete).not.toHaveBeenCalled()
  })

  it('error 帧已表达失败时，不再额外报「不完整」', async () => {
    fetchMock.mockResolvedValue(
      okResponse(['data: {"type":"error","message":"生成失败","code":"internal"}\n\n']),
    )

    const onError = vi.fn()
    const onIncomplete = vi.fn()
    await streamNotebookChat(NOTEBOOK_ID, REQUEST, { onError, onIncomplete })

    expect(onError).toHaveBeenCalledWith('生成失败')
    expect(onIncomplete).not.toHaveBeenCalled()
  })


  it('旧后端帧不带 seq 时不误报不完整', async () => {
    fetchMock.mockResolvedValue(
      okResponse([
        'data: {"type":"token","text":"旧"}\n\n',
        `data: ${JSON.stringify({
          type: 'done',
          conversation_id: 'conv-1',
          knowledge_points: [],
          selected_tools: [],
        })}\n\n`,
      ]),
    )

    const onIncomplete = vi.fn()
    await streamNotebookChat(NOTEBOOK_ID, REQUEST, { onIncomplete })

    expect(onIncomplete).not.toHaveBeenCalled()
  })

  it('done.last_seq 与最后一帧对不上时判不完整（尾部丢帧）', async () => {
    fetchMock.mockResolvedValue(
      okResponse([
        'data: {"type":"token","text":"一","seq":1}\n\n',
        'data: {"type":"token","text":"二","seq":2}\n\n',
        `data: ${JSON.stringify({
          type: 'done',
          conversation_id: 'conv-1',
          knowledge_points: [],
          selected_tools: [],
          seq: 3,
          last_seq: 2,
        })}\n\n`,
      ]),
    )

    const onIncomplete = vi.fn()
    await streamNotebookChat(NOTEBOOK_ID, REQUEST, { onIncomplete })

    expect(onIncomplete).toHaveBeenCalledTimes(1)
  })


  it('tool_call / tool_result 派发到对应回调', async () => {
    fetchMock.mockResolvedValue(
      okResponse([
        'data: {"type":"tool_call","name":"search_evidence","arguments":{"query":"实验三"}}\n\n',
        'data: {"type":"tool_result","name":"search_evidence","ok":true,"detail":"新增 2 段"}\n\n',
      ]),
    )

    const calls: Array<[string, Record<string, unknown>]> = []
    const results: Array<[string, boolean, string]> = []
    await streamNotebookChat(NOTEBOOK_ID, REQUEST, {
      onToolCall: (name, args) => calls.push([name, args]),
      onToolResult: (name, ok, detail) => results.push([name, ok, detail]),
    })

    expect(calls).toEqual([['search_evidence', { query: '实验三' }]])
    expect(results).toEqual([['search_evidence', true, '新增 2 段']])
  })

})
