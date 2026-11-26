// S2 页图：原文预览页头「第 12 页 · 2 张图」的真浏览器验证（纯前端 + 拦截 /api/**）
// 用法：BASE_URL=http://localhost:5199 node e2e/s2-page-images-verify.mjs
//
// 不连真后端、不碰用户正在跑的 8000/5173：所有 /api/** 由 page.route 拦下返回 canned 数据。
// 走的是真实 UI 路径：历史消息里的 [1] → MessageList 打开预览 → SourceViewer 拉页图接口。
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.env.BASE_URL ?? 'http://localhost:5199'
const SHOT_DIR = 'e2e/shots/s2-page-images'
mkdirSync(SHOT_DIR, { recursive: true })

const NOTEBOOK = 'nb-s2'
const FILE_ID = 'f-s2'
const DOC_TITLE = 'Chapter 03--词法分析.pdf'
const PAGE = 12
const TINY_PDF_B64 =
  'JVBERi0xLjcKJcK1wrYKJSBXcml0dGVuIGJ5IE11UERGIDEuMjguNgoKMSAwIG9iago8PC9UeXBlL0NhdGFsb2cvUGFnZXMgMiAwIFIvSW5mbzw8L1Byb2R1Y2VyKE11UERGIDEuMjguNik+Pj4+CmVuZG9iagoKMiAwIG9iago8PC9UeXBlL1BhZ2VzL0NvdW50IDEvS2lkc1s0IDAgUl0+PgplbmRvYmoKCjMgMCBvYmoKPDwvRm9udDw8L2hlbHYgNSAwIFI+Pj4+CmVuZG9iagoKNCAwIG9iago8PC9UeXBlL1BhZ2UvTWVkaWFCb3hbMCAwIDIwMCAxMDBdL1JvdGF0ZSAwL1Jlc291cmNlcyAzIDAgUi9QYXJlbnQgMiAwIFIvQ29udGVudHNbNiAwIFJdPj4KZW5kb2JqCgo1IDAgb2JqCjw8L1R5cGUvRm9udC9TdWJ0eXBlL1R5cGUxL0Jhc2VGb250L0hlbHZldGljYS9FbmNvZGluZy9XaW5BbnNpRW5jb2Rpbmc+PgplbmRvYmoKCjYgMCBvYmoKPDwvTGVuZ3RoIDgyPj4Kc3RyZWFtCgpxCkJUCjEgMCAwIDEgMjAgNTAgVG0KL2hlbHYgOSBUZiBbPDQzNjg2MTcwNzQ2NTcyMjAzMDMzMjA3MDYxNjc2NTIwMzEzMj5dVEoKRVQKUQoKZW5kc3RyZWFtCmVuZG9iagoKeHJlZgowIDcKMDAwMDAwMDAwMCA2NTUzNSBmIAowMDAwMDAwMDQyIDAwMDAwIG4gCjAwMDAwMDAxMjAgMDAwMDAgbiAKMDAwMDAwMDE3MiAwMDAwMCBuIAowMDAwMDAwMjEzIDAwMDAwIG4gCjAwMDAwMDAzMjAgMDAwMDAgbiAKMDAwMDAwMDQwOSAwMDAwMCBuIAoKdHJhaWxlcgo8PC9TaXplIDcvUm9vdCAxIDAgUi9JRFs8NjRDMzkwMEVDMkIzNDg2QjJBN0Y3REMyOThDMkI4N0U+PDgxOTU4QTg1RUExOEI2QTdDMUM3NEQxM0RGQjAzNEFFPl0+PgpzdGFydHhyZWYKNTQwCiUlRU9GCg=='

let failures = 0
function report(label, ok, extra = '') {
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${label}${extra ? '  ' + extra : ''}`)
  if (!ok) {
    failures += 1
    process.exitCode = 1
  }
}

const summary = {
  notebook_id: NOTEBOOK,
  title: '编译原理',
  created_at: '2026-11-26T08:00:00Z',
  updated_at: '2026-11-26T08:00:00Z',
  last_message_at: '2026-11-26T08:00:00Z',
  file_count: 1,
  message_count: 2,
  is_pinned: false,
  is_archived: false,
}
const file = {
  file_id: FILE_ID,
  title: DOC_TITLE,
  doc_type: 'pdf',
  category: 'material',
  chunk_count: 9,
  added_at: '2026-11-26T08:00:00Z',
  is_enabled: true,
}
const json = (route, body) =>
  route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) })

const browser = await chromium.launch()
const context = await browser.newContext({ viewport: { width: 1440, height: 900 } })
await context.addInitScript(() => {
  localStorage.setItem('access_token', 'e2e-token')
  localStorage.setItem('refresh_token', 'e2e-refresh')
  localStorage.setItem('username', 's2verify')
})
const page = await context.newPage()

const consoleErrors = []
page.on('console', (m) => {
  if (m.type() === 'error') consoleErrors.push(m.text())
})
page.on('pageerror', (e) => consoleErrors.push(String(e)))

let pageImagesCalls = 0
await page.route(
  (url) => url.pathname.startsWith('/api/'),
  async (route) => {
    const url = new URL(route.request().url())
    const path = url.pathname

    if (path === '/api/notebooks') return json(route, { notebooks: [summary] })
    if (path === `/api/notebooks/${NOTEBOOK}`)
      return json(route, { ...summary, files: [file] })
    if (path === `/api/notebooks/${NOTEBOOK}/messages`)
      return json(route, {
        messages: [
          {
            role: 'user',
            content: '状态转换图在哪一页？',
            created_at: '2026-11-26T08:01:00Z',
            sources: null,
            stages: null,
            selected_tools: null,
          },
          {
            role: 'assistant',
            content: '状态转换图在第 12 页 [1]。',
            created_at: '2026-11-26T08:01:05Z',
            stages: ['检索资料', '生成回答'],
            selected_tools: [],
            sources: [
              {
                doc_title: DOC_TITLE,
                chunk_index: 3,
                score: 0.8123,
                content: '状态转换图：num1…num5 五个状态。',
                file_id: FILE_ID,
                page_number: PAGE,
                number: 1,
              },
            ],
          },
        ],
      })
    if (path === `/api/notebooks/${NOTEBOOK}/files/${FILE_ID}/raw`)
      return route.fulfill({
        status: 200,
        contentType: 'application/pdf',
        body: Buffer.from(TINY_PDF_B64, 'base64'),
      })
    if (path === `/api/notebooks/${NOTEBOOK}/files/${FILE_ID}/page-images`) {
      pageImagesCalls += 1
      return json(route, {
        scanned: true,
        // 页面 12 有 2 张；别的页也有图，用来证明前端按页取
        pages: [
          { page_number: 12, count: 2 },
          { page_number: 29, count: 1 },
        ],
      })
    }
    return json(route, {})
  },
)

await page.goto(`${BASE}/`, { waitUntil: 'domcontentloaded' })

// 列表里点开笔记本
const notebookEntry = page.getByText('编译原理', { exact: false }).first()
await notebookEntry.waitFor({ state: 'visible', timeout: 15_000 })
await notebookEntry.click()

// 点正文里的 [1] 打开原文预览
const citation = page.locator('a.citation').first()
await citation.waitFor({ state: 'visible', timeout: 15_000 })
await citation.click()

const pageLabel = page.locator('.source-viewer__page')
await pageLabel.waitFor({ state: 'visible', timeout: 15_000 })
await page.waitForTimeout(400)

const header = (await pageLabel.innerText()).replace(/\s+/g, ' ').trim()
report('页头补上「第 12 页 · 2 张图」', header === '第 12 页 · 2 张图', JSON.stringify(header))
report('页图接口被调用一次', pageImagesCalls >= 1, `calls=${pageImagesCalls}`)
report('原文 iframe 仍在渲染', await page.locator('.source-viewer__frame').count() === 1)

await page.screenshot({
  path: `${SHOT_DIR}/source-viewer-page-images.png`,
  fullPage: false,
})

const fatal = consoleErrors.filter((text) => !text.includes('Failed to load resource'))
report('控制台没有报错', fatal.length === 0, fatal.slice(0, 3).join(' | '))

await browser.close()
console.log(`\n截图：${SHOT_DIR}/source-viewer-page-images.png`)
