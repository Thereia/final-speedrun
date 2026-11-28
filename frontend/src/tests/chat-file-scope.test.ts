// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import type { ChatStreamHandlers } from '../api/chat'
import type { NotebookDetail, NotebookFile } from '../api/notebooks'
import type { ChatHistoryMessage } from '../types'

/**
 * 「只在这些资料里检索」的前端一半：选择器 + 请求体。
 *
 * 两件事分开钉：
 * - 请求体：省略 / 空数组都等于「全部」，「部分选择」才传 `file_ids`；
 *   重新生成沿用上一条提问当时的范围，不读选择器的当前状态；
 * - 界面：选择器只列课件（试卷不进检索），全选 / 部分选 / 全不选都能提交。
 */

const api = vi.hoisted(() => ({
  listNotebooks: vi.fn(),
  createNotebook: vi.fn(),
  getNotebook: vi.fn(),
  updateNotebook: vi.fn(),
  deleteNotebook: vi.fn(),
}))
const chatApi = vi.hoisted(() => ({
  streamNotebookChat: vi.fn(),
  loadNotebookMessages: vi.fn(),
}))

vi.mock('../api/notebooks', () => api)
vi.mock('../api/chat', () => chatApi)

import { useNotebooksStore } from '../stores/notebooks'
import InputBar from '../components/ChatBox/InputBar.vue'

function file(
  patch: Partial<NotebookFile> & { file_id: string; title: string },
): NotebookFile {
  return {
    doc_type: 'pdf',
    category: 'material',
    chunk_count: 8,
    added_at: '2026-11-25T10:00:00Z',
    is_enabled: true,
    ...patch,
  }
}

const LEX = 'f-lex'
const PARSE = 'f-parse'
const EXAM = 'f-exam'

const FILES: NotebookFile[] = [
  file({ file_id: LEX, title: 'Chapter 02--词法分析.pdf' }),
  file({ file_id: PARSE, title: 'Chapter 03--语法分析.pdf' }),
  // 试卷不切块、不参与向量检索：选择器不该列它
  file({ file_id: EXAM, title: '2025 期末真题.pdf', category: 'exam', chunk_count: 0 }),
]

function detail(files: NotebookFile[]): NotebookDetail {
  return {
    notebook_id: 'nb-1',
    title: '编译原理',
    created_at: '2026-11-17T08:00:00Z',
    files,
  }
}

/** 让替身按剧本回调一次（先正文、再 done） */
function replyWith(content = '答'): void {
  chatApi.streamNotebookChat.mockImplementation(
    async (_notebookId: string, _request: unknown, handlers?: ChatStreamHandlers) => {
      handlers?.onToken?.(content)
      handlers?.onDone?.({
        notebook_id: 'nb-1',
        knowledge_points: [],
        selected_tools: [],
      })
    },
  )
}

/** 最近一次提交的请求体（第 2 个参数是 body，signal 在同一个对象里） */
function lastBody(): Record<string, unknown> {
  const calls = chatApi.streamNotebookChat.mock.calls
  expect(calls.length).toBeGreaterThan(0)
  return calls[calls.length - 1][1] as Record<string, unknown>
}

async function mountInputBar() {
  const pinia = createPinia()
  setActivePinia(pinia)
  const store = useNotebooksStore()
  store.currentNotebookId = 'nb-1'
  store.currentNotebook = detail(FILES)
  const wrapper = mount(InputBar, { global: { plugins: [pinia] } })
  await flushPromises()
  return { wrapper, store }
}

/** 打开选择器（触发按钮自带 aria-expanded） */
async function openPicker(wrapper: ReturnType<typeof mount>) {
  await wrapper.get('.file-scope__trigger').trigger('click')
  await flushPromises()
}

async function toggleFile(wrapper: ReturnType<typeof mount>, fileId: string): Promise<void> {
  const input = wrapper.get(`.file-scope__input[data-file-id="${fileId}"]`)
  await input.setValue(!(input.element as HTMLInputElement).checked)
  await flushPromises()
}

/** 全选 / 全不选按钮（data-scope 是给测试与无障碍共用的稳定钩子） */
async function pressScope(
  wrapper: ReturnType<typeof mount>,
  action: 'all' | 'none',
): Promise<void> {
  await wrapper.get(`.file-scope__action[data-scope="${action}"]`).trigger('click')
  await flushPromises()
}

function scopeLabel(wrapper: ReturnType<typeof mount>): string {
  return wrapper.get('.file-scope__trigger').text()
}

beforeEach(() => {
  localStorage.clear()
  chatApi.streamNotebookChat.mockReset()
  chatApi.loadNotebookMessages.mockReset().mockResolvedValue([])
  api.listNotebooks.mockReset().mockResolvedValue([])
  api.getNotebook.mockReset()
  replyWith()
})

afterEach(() => {
  vi.restoreAllMocks()
  document.body.innerHTML = ''
})

// --------------------------------------------------------------------------
// 请求体：省略 / 空 / 部分
// --------------------------------------------------------------------------

describe('检索范围进请求体', () => {
  it('默认全选：请求体不带 file_ids（= 全部，与改动前一致）', async () => {
    const { store } = await mountInputBar()

    await store.send('讲讲词法分析')

    expect('file_ids' in lastBody()).toBe(false)
  })

  it('一份都不勾也是「全部」：不发空数组（空数组在契约里同义于省略）', async () => {
    const { wrapper, store } = await mountInputBar()
    await openPicker(wrapper)
    await pressScope(wrapper, 'none')

    await store.send('讲讲词法分析')

    expect('file_ids' in lastBody()).toBe(false)
    expect(scopeLabel(wrapper)).toContain('全部 2 份课件')
  })

  it('部分选：请求体只带勾上的那几份', async () => {
    const { wrapper, store } = await mountInputBar()
    await openPicker(wrapper)
    await toggleFile(wrapper, PARSE)

    await store.send('讲讲词法分析')

    expect(lastBody().file_ids).toEqual([LEX])
  })

  it('全部重新勾上：又回到不带 file_ids', async () => {
    const { wrapper, store } = await mountInputBar()
    await openPicker(wrapper)
    await toggleFile(wrapper, PARSE)
    await pressScope(wrapper, 'all')

    await store.send('讲讲词法分析')

    expect('file_ids' in lastBody()).toBe(false)
    expect(scopeLabel(wrapper)).toContain('全部 2 份课件')
  })
})

// --------------------------------------------------------------------------
// 重新生成的范围
// --------------------------------------------------------------------------

describe('重新生成沿用上一条提问的范围', () => {
  it('改完选择器再重跑，问的还是当时那几份资料', async () => {
    const { wrapper, store } = await mountInputBar()
    await openPicker(wrapper)
    await toggleFile(wrapper, PARSE)
    await store.send('讲讲词法分析')
    expect(lastBody().file_ids).toEqual([LEX])

    // 用户事后把勾选改回全选，再点「重新生成」：范围不该悄悄变宽
    await pressScope(wrapper, 'all')
    await store.regenerate()

    expect(lastBody().regenerate).toBe(true)
    expect(lastBody().file_ids).toEqual([LEX])
  })

  it('没设范围的提问，重新生成也不带 file_ids', async () => {
    const { store } = await mountInputBar()
    await store.send('讲讲词法分析')

    await store.regenerate()

    expect(lastBody().regenerate).toBe(true)
    expect('file_ids' in lastBody()).toBe(false)
  })
})

// --------------------------------------------------------------------------
// 刷新之后：范围从库里来
// --------------------------------------------------------------------------

/**
 * 一条历史消息（后端 `GET /messages` 的形状）。
 *
 * 用 `as unknown as ChatHistoryMessage` 是故意的：`file_ids` 是这次才加上的字段，
 * 直接写进对象字面量的话，红的那一步会挂在类型检查上——那就不是「行为错了」的
 * 证据了。这里让类型检查闭嘴，红绿落在**发出去的请求体**上。
 */
function historyRow(row: Record<string, unknown>): ChatHistoryMessage {
  return row as unknown as ChatHistoryMessage
}

/** 刷新页面：内存清空，消息全部从历史接口重建 */
async function refresh(
  store: ReturnType<typeof useNotebooksStore>,
  history: ChatHistoryMessage[],
): Promise<void> {
  chatApi.loadNotebookMessages.mockResolvedValue(history)
  api.getNotebook.mockResolvedValue(detail(FILES))
  await store.openNotebook('nb-1')
  await flushPromises()
}

const STORED_SCOPE_HISTORY: ChatHistoryMessage[] = [
  historyRow({
    role: 'user',
    content: '讲讲词法分析',
    created_at: '2026-11-28T10:00:00Z',
    sources: null,
    file_ids: [LEX],
  }),
  historyRow({
    role: 'assistant',
    content: '词法分析把字符流切成记号',
    created_at: '2026-11-28T10:00:01Z',
    sources: [],
    stages: [],
    file_ids: null,
  }),
]

describe('刷新后重新生成：范围以库里那条消息为准', () => {
  it('历史带回的范围就是重新生成要带的范围', async () => {
    const { store } = await mountInputBar()
    await refresh(store, STORED_SCOPE_HISTORY)

    await store.regenerate()

    expect(lastBody().regenerate).toBe(true)
    // 刷新之后内存里没有任何「当时勾了什么」的痕迹，这一份只能来自历史
    expect(lastBody().file_ids).toEqual([LEX])
  })

  it('历史里是 null 的提问（全部资料）重新生成也不带 file_ids', async () => {
    const { store } = await mountInputBar()
    await refresh(store, [
      historyRow({
        role: 'user',
        content: '讲讲词法分析',
        created_at: '2026-11-28T10:00:00Z',
        sources: null,
        file_ids: null,
      }),
      historyRow({
        role: 'assistant',
        content: '答',
        created_at: '2026-11-28T10:00:01Z',
        sources: [],
      }),
    ])

    await store.regenerate()

    expect(lastBody().regenerate).toBe(true)
    expect('file_ids' in lastBody()).toBe(false)
  })

  it('选择器的当前状态不参与：刷新后勾选回到全选，重跑仍用库里那份', async () => {
    const { wrapper, store } = await mountInputBar()
    await refresh(store, STORED_SCOPE_HISTORY)
    expect(scopeLabel(wrapper)).toContain('全部 2 份课件')

    await store.regenerate()

    expect(lastBody().file_ids).toEqual([LEX])
  })
})

// --------------------------------------------------------------------------
// 选择器本身
// --------------------------------------------------------------------------

describe('资料选择器', () => {
  it('只列课件，不列试卷', async () => {
    const { wrapper } = await mountInputBar()
    await openPicker(wrapper)

    const ids = wrapper
      .findAll('.file-scope__input')
      .map((input) => input.attributes('data-file-id'))
    expect(ids).toEqual([LEX, PARSE])
    expect(wrapper.text()).toContain('试卷不参与检索')
  })

  it('取消勾一份后触发器显示「已选 1/2 份课件」', async () => {
    const { wrapper } = await mountInputBar()
    await openPicker(wrapper)
    expect(scopeLabel(wrapper)).toContain('全部 2 份课件')

    await toggleFile(wrapper, PARSE)

    expect(scopeLabel(wrapper)).toContain('已选 1/2 份课件')
  })

  it('全不选后是「全部」而不是「0 份」：界面的说法与真正提交的一致', async () => {
    const { store, wrapper } = await mountInputBar()
    await openPicker(wrapper)
    await pressScope(wrapper, 'none')

    expect(scopeLabel(wrapper)).toContain('全部 2 份课件')
    expect(store.requestFileIds()).toBeUndefined()
  })

  it('一份课件都没有时说明原因，不是空白一片', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    const store = useNotebooksStore()
    store.currentNotebookId = 'nb-1'
    store.currentNotebook = detail([FILES[2]])
    const wrapper = mount(InputBar, { global: { plugins: [pinia] } })
    await flushPromises()

    expect(scopeLabel(wrapper)).toContain('还没有课件')
    await openPicker(wrapper)
    expect(wrapper.text()).toContain('这个笔记本还没有课件资料')
  })
})
