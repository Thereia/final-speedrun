// 合并单 id 后的工作区验收：左栏笔记本、切本、新建笔记本、流式 done 回填。
//
// 和 verify-right-column.mjs 同一套做法：真浏览器 + 拦 /api/** 造一份假后端，
// 量的是「用户点得到、看得到」的行为；控制台一报错就算失败。
// 截图存到 docs/prototype/after/。
//
// 用法：先在 frontend 下 pnpm build，然后 node scripts/verify-merged-workspace.mjs
import { spawn } from 'node:child_process'
import { mkdirSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'

const HERE = path.dirname(fileURLToPath(import.meta.url))
const FRONTEND = path.resolve(HERE, '..')
const SHOTS = path.resolve(FRONTEND, '..', 'docs', 'prototype', 'after')
const PORT = 4181
const BASE = `http://localhost:${PORT}`

const files = [
  { file_id: 'f-1', title: '第10章 事务与并发控制.pdf', doc_type: 'pdf', category: 'material', chunk_count: 48, added_at: '2026-11-20T08:00:00Z', is_enabled: true },
  { file_id: 'f-2', title: '第9章 关系查询处理.pdf', doc_type: 'pdf', category: 'material', chunk_count: 37, added_at: '2026-11-20T08:01:00Z', is_enabled: true },
  { file_id: 'f-3', title: '英文原版 Chapter 10.pdf', doc_type: 'pdf', category: 'material', chunk_count: 52, added_at: '2026-11-20T08:02:00Z', is_enabled: false },
  { file_id: 'f-4', title: '实验指导书.pdf', doc_type: 'pdf', category: 'exam', chunk_count: 0, added_at: '2026-11-20T08:03:00Z' },
  { file_id: 'f-5', title: '2024 期末试卷.pdf', doc_type: 'pdf', category: 'exam', chunk_count: 0, added_at: '2026-11-20T08:04:00Z' },
]

const messages = {
  'nb-1': [
    { role: 'user', content: '实验三的评分是怎么构成的？', created_at: '2026-11-24T12:58:00Z', sources: null },
    {
      role: 'assistant',
      content: [
        '**结论**：实验三按「报告 40 + 现场演示 60」计 100 分，占总评 15%[E1]。',
        '',
        '- 报告：40 分，含设计、测试与结论三段[E1]',
        '- 现场演示：60 分，按功能完成度与答辩打分[E1]',
        '',
        '迟交：每天扣 5 分，最多扣 20 分；超过 4 天记 0 分[E2]。',
      ].join('\n'),
      created_at: '2026-11-24T12:58:30Z',
      sources: [
        { doc_title: '实验指导书.pdf', chunk_index: 11, score: 0.91, content: '实验三成绩按 15% 计入课程总评。', file_id: 'f-4', page_number: 12, number: 1 },
        { doc_title: '实验指导书.pdf', chunk_index: 12, score: 0.88, content: '逾期超过 4 天按 0 分计。', file_id: 'f-4', page_number: 13, number: 2 },
      ],
      stages: ['检索文档', '组织回答'],
      selected_tools: ['retrieve_materials'],
    },
  ],
  'nb-2': [
    { role: 'user', content: '时间片轮转的缺点是？', created_at: '2026-11-22T19:00:00Z', sources: null },
    { role: 'assistant', content: '上下文切换开销大。', created_at: '2026-11-22T19:00:20Z', sources: null, stages: ['组织回答'], selected_tools: null },
  ],
  'nb-pin': [
    { role: 'user', content: 'LR(1) 和 SLR 的区别？', created_at: '2026-11-23T21:00:00Z', sources: null },
    { role: 'assistant', content: 'LR(1) 的展望符集合更精确。', created_at: '2026-11-23T21:00:30Z', sources: null },
  ],
}

const notebooks = [
  { notebook_id: 'nb-pin', title: '编译原理 · 期末冲刺', created_at: '2026-11-18T08:00:00Z', updated_at: '2026-11-23T21:00:00Z', last_message_at: '2026-11-23T21:00:00Z', file_count: 4, message_count: 26, is_pinned: true, is_archived: false },
  { notebook_id: 'nb-1', title: '数据库系统原理', created_at: '2026-11-20T08:00:00Z', updated_at: '2026-11-24T12:00:00Z', last_message_at: '2026-11-24T12:58:30Z', file_count: files.length, message_count: 18, is_pinned: false, is_archived: false },
  { notebook_id: 'nb-2', title: '操作系统 · 进程调度', created_at: '2026-11-19T08:00:00Z', updated_at: '2026-11-22T19:00:00Z', last_message_at: '2026-11-22T19:00:20Z', file_count: 2, message_count: 8, is_pinned: false, is_archived: false },
  { notebook_id: 'nb-old', title: '暑假预习 · 线性代数', created_at: '2026-08-01T08:00:00Z', updated_at: '2026-08-03T19:00:00Z', last_message_at: null, file_count: 0, message_count: 0, is_pinned: false, is_archived: true },
]

let nextNewId = 1
const requests = []

function json(route, body, status = 200) {
  return route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) })
}

function summaryOf(notebookId) {
  return notebooks.find((item) => item.notebook_id === notebookId)
}

function detailOf(notebookId) {
  const notebook = summaryOf(notebookId)
  return {
    ...notebook,
    files: notebookId === 'nb-1' ? files : [],
  }
}

function sseBody(notebookId) {
  const frames = [
    { type: 'stage', stage: 'retrieve', label: '检索文档', seq: 1 },
    { type: 'token', text: '这是 mock 回答。', seq: 2 },
    {
      type: 'done',
      notebook_id: notebookId,
      knowledge_points: ['测试'],
      selected_tools: [],
      seq: 3,
      last_seq: 3,
    },
  ]
  return frames.map((frame) => `data: ${JSON.stringify(frame)}\n\n`).join('')
}

async function routeApi(page) {
  await page.route('**/api/**', async (route) => {
    const request = route.request()
    const { pathname } = new URL(request.url())
    const method = request.method()
    requests.push(`${method} ${pathname}`)

    // 流式对话：按契约回 token + done（done 只带 notebook_id）
    const streamMatch = pathname.match(/^\/api\/notebooks\/([^/]+)\/chat\/stream$/)
    if (streamMatch && method === 'POST') {
      const notebookId = streamMatch[1]
      const notebook = summaryOf(notebookId)
      if (!notebook) return json(route, { code: 404, message: '笔记本不存在' }, 404)
      const body = JSON.parse(request.postData() ?? '{}')
      if ('conversation_id' in body) {
        throw new Error('请求体里还有 conversation_id')
      }
      const now = new Date().toISOString()
      messages[notebookId] = [
        ...(messages[notebookId] ?? []),
        { role: 'user', content: body.message, created_at: now, sources: null },
        {
          role: 'assistant',
          content: '这是 mock 回答。',
          created_at: now,
          sources: null,
          knowledge_points: ['测试'],
          stages: ['检索文档'],
          selected_tools: [],
        },
      ]
      notebook.message_count = (messages[notebookId] ?? []).length
      notebook.last_message_at = now
      return route.fulfill({
        status: 200,
        headers: { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache' },
        body: sseBody(notebookId),
      })
    }

    if (pathname === '/api/notebooks' && method === 'GET') {
      return json(route, { notebooks })
    }
    if (pathname === '/api/notebooks' && method === 'POST') {
      const body = JSON.parse(request.postData() ?? '{}')
      const created = {
        notebook_id: `nb-new-${nextNewId++}`,
        title: body.title,
        created_at: new Date().toISOString(),
        updated_at: new Date().toISOString(),
        last_message_at: null,
        file_count: 0,
        message_count: 0,
        is_pinned: false,
        is_archived: false,
      }
      notebooks.unshift(created)
      return json(route, created)
    }

    const oneMatch = pathname.match(/^\/api\/notebooks\/([^/]+)$/)
    if (oneMatch) {
      const notebookId = oneMatch[1]
      if (!summaryOf(notebookId)) return json(route, { code: 404, message: '笔记本不存在' }, 404)
      if (method === 'GET') return json(route, detailOf(notebookId))
      if (method === 'PATCH') {
        const patch = JSON.parse(request.postData() ?? '{}')
        Object.assign(summaryOf(notebookId), patch)
        summaryOf(notebookId).updated_at = new Date().toISOString()
        return json(route, summaryOf(notebookId))
      }
      if (method === 'DELETE') {
        const index = notebooks.findIndex((item) => item.notebook_id === notebookId)
        notebooks.splice(index, 1)
        return route.fulfill({ status: 204 })
      }
    }

    const messagesMatch = pathname.match(/^\/api\/notebooks\/([^/]+)\/messages$/)
    if (messagesMatch && method === 'GET') {
      const notebookId = messagesMatch[1]
      if (!summaryOf(notebookId)) return json(route, { code: 404, message: '笔记本不存在' }, 404)
      return json(route, { messages: messages[notebookId] ?? [] })
    }
    if (pathname.includes('/files/')) {
      return route.fulfill({ status: 200, contentType: 'application/pdf', body: '%PDF-1.4\n%%EOF' })
    }
    return json(route, {})
  })
}

const failures = []
function check(name, ok, detail) {
  console.log(`${ok ? '✓' : '✗'} ${name}${ok ? '' : ` —— ${JSON.stringify(detail)}`}`)
  if (!ok) failures.push(name)
}

async function waitForServer(timeoutMs = 30000) {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    try {
      const res = await fetch(BASE)
      if (res.ok) return
    } catch {
      // 还没起来
    }
    await new Promise((resolve) => setTimeout(resolve, 250))
  }
  throw new Error(`预览服务没起来：${BASE}`)
}

mkdirSync(SHOTS, { recursive: true })
const vite = path.join(FRONTEND, 'node_modules', 'vite', 'bin', 'vite.js')
const server = spawn(process.execPath, [vite, 'preview', '--port', String(PORT), '--strictPort'], {
  cwd: FRONTEND,
  stdio: 'ignore',
})

const consoleErrors = []
let browser
try {
  await waitForServer()
  browser = await chromium.launch()
  const page = await browser.newPage({ viewport: { width: 1600, height: 1000 }, deviceScaleFactor: 1 })
  page.on('console', (msg) => {
    if (msg.type() === 'error') consoleErrors.push(msg.text())
  })
  page.on('pageerror', (error) => consoleErrors.push(String(error)))
  await page.addInitScript(() => {
    localStorage.setItem('access_token', 'verify-token')
    localStorage.setItem('refresh_token', 'verify-refresh')
    localStorage.setItem('username', '刘')
    localStorage.setItem('notebook_active_id', 'nb-1')
  })
  await routeApi(page)
  await page.goto(BASE, { waitUntil: 'networkidle' })
  await page.waitForTimeout(600)

  /* 1. 打开就是一本：左栏笔记本、中栏当前对话、右栏资料 */
  const opened = await page.evaluate(() => ({
    rows: [...document.querySelectorAll('.notebook-list__item-title')].map((el) => el.textContent?.trim()),
    active: document.querySelector('.notebook-list__item--active .notebook-list__item-title')?.textContent?.trim(),
    archived: document.querySelector('.notebook-list__group-toggle')?.textContent?.replace(/\s+/g, ''),
    dropdown: !!document.querySelector('.nb-trigger'),
    picker: !!document.querySelector('.notebook-picker, .nb-trigger'),
    title: document.querySelector('.chat-box__title')?.textContent?.trim(),
    messages: [...document.querySelectorAll('.msg')].map((el) => el.textContent ?? ''),
    workspaceKeys: Object.keys(localStorage).filter((key) => key === 'notebook_active_id' || key.startsWith('chat_conversation_id:')),
  }))
  check('顶栏没有笔记本下拉（切换只留左栏）', !opened.dropdown && !opened.picker, [opened.dropdown, opened.picker])
  check('左栏只列笔记本（3 条未归档 + 归档分组）', opened.rows.length === 3 && opened.archived?.includes('已归档（1）'), [opened.rows, opened.archived])
  check('当前笔记本高亮为数据库系统原理', opened.active === '数据库系统原理', opened.active)
  check('打开即拉本本消息', opened.messages.length === 2 && opened.messages[1]?.includes('实验三'), opened.messages.map((text) => text.slice(0, 12)))
  check('localStorage 只有 notebook_active_id 一个工作区键', JSON.stringify(opened.workspaceKeys) === '["notebook_active_id"]', opened.workspaceKeys)
  check('请求数：列表 + 详情 + 消息（没有第二层对话请求）', requests.filter((item) => item.includes('/conversations')).length === 0 && requests.includes('GET /api/notebooks/nb-1') && requests.includes('GET /api/notebooks/nb-1/messages'), requests)

  /* 1b. 拖左栏手柄：实时变宽，松手落盘，刷新后恢复 */
  const beforeDrag = await page.evaluate(() => {
    const rail = document.querySelector('.shell__rail')
    const handle = document.querySelector('.shell__handle--rail')
    const rect = handle?.getBoundingClientRect()
    return {
      width: Math.round(rail.getBoundingClientRect().width),
      handle: !!handle && getComputedStyle(handle).cursor === 'col-resize',
      point: rect ? { x: rect.left, y: Math.round(rect.top + rect.height / 2) } : null,
      stored: localStorage.getItem('layout_rail_width'),
    }
  })
  check('左栏有拖拽手柄（默认 264px）', beforeDrag.handle && beforeDrag.width === 264 && beforeDrag.stored === null, beforeDrag)
  await page.mouse.move(beforeDrag.point.x, beforeDrag.point.y)
  await page.mouse.down()
  await page.mouse.move(beforeDrag.point.x + 80, beforeDrag.point.y, { steps: 6 })
  await page.mouse.up()
  await page.waitForTimeout(150)
  const dragged = await page.evaluate(() => ({
    width: Math.round(document.querySelector('.shell__rail').getBoundingClientRect().width),
    stored: localStorage.getItem('layout_rail_width'),
    valuenow: document.querySelector('.shell__handle--rail')?.getAttribute('aria-valuenow'),
  }))
  check('拖左栏手柄向右 80px：宽度实时变宽并落盘', Math.abs(dragged.width - 344) <= 2 && dragged.stored === '344' && dragged.valuenow === '344', dragged)
  await page.screenshot({ path: path.join(SHOTS, 'merged-dragged-rail.png') })
  await page.reload({ waitUntil: 'networkidle' })
  await page.waitForTimeout(500)
  const restored = await page.evaluate(() => Math.round(document.querySelector('.shell__rail').getBoundingClientRect().width))
  check('刷新后恢复拖动后的左栏宽度', Math.abs(restored - 344) <= 2, restored)

  // 点正文角标：右栏资料 + 原文，与 9acc50c 的样子一致
  await page.click('a.citation')
  await page.waitForTimeout(500)
  const side = await page.evaluate(() => ({
    preview: !!document.querySelector('.shell__side--preview'),
    children: [...document.querySelectorAll('.shell__side > *')].map((el) => el.className),
  }))
  check('右栏资料 + 原文并存', side.preview && side.children.join('|') === 'file-panel|source-viewer', side)
  await page.screenshot({ path: path.join(SHOTS, 'merged-workspace.png') })

  /* 2. 切本：标题、消息都换成新的一本，旧消息不残留 */
  // 左栏第 3 行是「操作系统 · 进程调度」
  const rows = await page.$$('.notebook-list__item')
  await rows[2].click()
  await page.waitForTimeout(600)
  const switched = await page.evaluate(() => ({
    title: document.querySelector('.chat-box__title')?.textContent?.trim(),
    text: document.querySelector('.message-list')?.textContent ?? '',
    preview: !!document.querySelector('.shell__side--preview'),
    stored: localStorage.getItem('notebook_active_id'),
  }))
  check('切本后标题换成新的一本', switched.title === '操作系统 · 进程调度', switched.title)
  check('切本后旧消息不残留', switched.text.includes('时间片轮转') && !switched.text.includes('实验三'), switched.text.slice(0, 40))
  check('切本后关掉上一本的原文', !switched.preview, switched.preview)
  check('刷新会回到新的一本', switched.stored === 'nb-2', switched.stored)
  await page.screenshot({ path: path.join(SHOTS, 'merged-switch.png') })

  /* 3. 新建笔记本 = 新建空本并直接进入 */
  await page.click('.notebook-list__create')
  await page.waitForTimeout(700)
  const created = await page.evaluate(() => ({
    title: document.querySelector('.chat-box__title')?.textContent?.trim(),
    empty: !!document.querySelector('.message-list__empty'),
    stored: localStorage.getItem('notebook_active_id'),
    rows: document.querySelectorAll('.notebook-list__item').length,
  }))
  check('新建笔记本并进入', created.title === '新的笔记本' && created.empty && created.stored === 'nb-new-1', created)
  check('新笔记本立刻出现在左栏', created.rows === 4, created.rows)
  await page.screenshot({ path: path.join(SHOTS, 'merged-new-session.png') })

  /* 4. 流式 done 帧回填 notebook_id：消息落进这本，列表计数跟着刷新 */
  await page.fill('.input-bar__textarea', '新本里问一句')
  await page.click('.input-bar__send')
  await page.waitForFunction(
    () => document.querySelector('.message-list')?.textContent?.includes('这是 mock 回答。'),
    { timeout: 10000 },
  )
  await page.waitForTimeout(500)
  const streamed = await page.evaluate(() => ({
    text: document.querySelector('.message-list')?.textContent ?? '',
    stored: localStorage.getItem('notebook_active_id'),
    activeRow: document.querySelector('.notebook-list__item--active')?.textContent ?? '',
    keys: Object.keys(localStorage).filter((key) => key.startsWith('notebook') || key.startsWith('chat_conversation_id:')),
  }))
  check('流式回答渲染进当前这本', streamed.text.includes('新本里问一句') && streamed.text.includes('这是 mock 回答。'), streamed.text.slice(0, 40))
  check('done 帧后仍指向当前本（唯一 id）', streamed.stored === 'nb-new-1', streamed.stored)
  check('done 后列表计数刷新为 2 条', streamed.activeRow.includes('2 条'), streamed.activeRow)
  check('流式后仍只有一个工作区键', JSON.stringify(streamed.keys) === '["notebook_active_id"]', streamed.keys)
  await page.screenshot({ path: path.join(SHOTS, 'merged-stream.png') })

  check('浏览器控制台没有报错', consoleErrors.length === 0, consoleErrors.slice(0, 3))
} finally {
  await browser?.close()
  server.kill()
}

if (failures.length > 0) {
  console.error(`\n合并工作区验收失败 ${failures.length} 项：${failures.join('、')}`)
  process.exit(1)
}
console.log('\n合并工作区验收全部通过，截图在 docs/prototype/after/')
