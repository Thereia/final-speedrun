// 右栏验收：资料面板 + 原文查看器。
//
// 为什么要一个真浏览器脚本：jsdom 看不到 CSS，而这一页的验收标准就是
// 版式（资料是否占满整列、行高/字号/复选框尺寸、两组行都没有元信息、拖宽后落盘）。
// 这里自己起 vite preview 的临时端口（4180），拦 /api/** 造数据，量真实布局，
// 截图存到 docs/prototype/after/，任何一条断言不过就以非 0 退出。
//
// 用法：先在 frontend 下 pnpm build，然后 node scripts/verify-right-column.mjs
import { spawn } from 'node:child_process'
import { mkdirSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'

const HERE = path.dirname(fileURLToPath(import.meta.url))
const FRONTEND = path.resolve(HERE, '..')
const SHOTS = path.resolve(FRONTEND, '..', 'docs', 'prototype', 'after')
const PORT = 4180
const BASE = `http://localhost:${PORT}`

/* ── 造一份和原型同形状的数据 ─────────────────────────── */
const files = [
  { file_id: 'f-1', title: '第10章 事务与并发控制.pdf', doc_type: 'pdf', category: 'material', chunk_count: 48, added_at: '2026-11-20T08:00:00Z', is_enabled: true },
  { file_id: 'f-2', title: '第9章 关系查询处理.pdf', doc_type: 'pdf', category: 'material', chunk_count: 37, added_at: '2026-11-20T08:01:00Z', is_enabled: true },
  { file_id: 'f-3', title: '英文原版 Chapter 10.pdf', doc_type: 'pdf', category: 'material', chunk_count: 52, added_at: '2026-11-20T08:02:00Z', is_enabled: false },
  { file_id: 'f-4', title: '实验指导书.pdf', doc_type: 'pdf', category: 'exam', chunk_count: 0, added_at: '2026-11-20T08:03:00Z' },
  { file_id: 'f-5', title: '2024 期末试卷.pdf', doc_type: 'pdf', category: 'exam', chunk_count: 0, added_at: '2026-11-20T08:04:00Z' },
]

const messages = [
  { role: 'user', content: '实验三的评分是怎么构成的？迟交怎么扣分？', created_at: '2026-11-24T12:58:00Z', sources: null },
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
    stages: ['retrieve', 'generate'],
    selected_tools: ['retrieve_materials'],
  },
]

function json(route, body) {
  return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) })
}

async function routeApi(page) {
  await page.route('**/api/**', async (route) => {
    const { pathname } = new URL(route.request().url())
    if (pathname === '/api/notebooks') {
      return json(route, {
        notebooks: [{ notebook_id: 'nb-1', title: '数据库系统原理', created_at: '2026-11-20T08:00:00Z', updated_at: '2026-11-24T12:00:00Z', last_message_at: '2026-11-24T12:58:30Z', file_count: files.length, message_count: messages.length, is_pinned: false, is_archived: false }],
      })
    }
    if (pathname === '/api/notebooks/nb-1') {
      return json(route, { notebook_id: 'nb-1', title: '数据库系统原理', created_at: '2026-11-20T08:00:00Z', files })
    }
    if (pathname === '/api/notebooks/nb-1/messages') {
      return json(route, { messages })
    }
    if (pathname.includes('/files/')) {
      return route.fulfill({ status: 200, contentType: 'application/pdf', body: '%PDF-1.4\n%%EOF' })
    }
    return json(route, {})
  })
}

async function seed(page) {
  await page.addInitScript(() => {
    localStorage.setItem('access_token', 'verify-token')
    localStorage.setItem('refresh_token', 'verify-refresh')
    localStorage.setItem('username', '刘')
    localStorage.setItem('notebook_active_id', 'nb-1')
  })
}

/* ── 量版式 ──────────────────────────────────────────── */
const readSide = (page) =>
  page.evaluate(() => {
    const css = (el, prop) => (el ? getComputedStyle(el).getPropertyValue(prop) : '')
    const px = (value) => Math.round(parseFloat(value))
    const box = (el) => (el ? el.getBoundingClientRect() : null)
    const side = document.querySelector('.shell__side')
    const panel = document.querySelector('.file-panel')
    const row = document.querySelector('.file-panel__row')
    const cb = document.querySelector('.file-panel__box')
    const checkedBox = document.querySelector('.file-panel__check input:checked + .file-panel__box')
    const sideRect = box(side)
    const panelRect = box(panel)
    const rowRect = box(row)
    return {
      children: side ? [...side.children].map((el) => el.className) : [],
      panelRatio: sideRect && panelRect ? panelRect.height / sideRect.height : 0,
      placeholders: document.querySelectorAll('.shell__viewer-empty, .shell__paper').length,
      placeholderText: side?.textContent?.includes('还没有打开原文') ?? false,
      title: document.querySelector('.file-panel__title')?.textContent?.trim() ?? '',
      titleColor: css(document.querySelector('.file-panel__title'), 'color'),
      titleSize: css(document.querySelector('.file-panel__title'), 'font-size'),
      count: document.querySelector('.file-panel__count')?.textContent?.trim() ?? '',
      upload: document.querySelector('.file-panel__upload')?.textContent?.trim() ?? '',
      badges: [...document.querySelectorAll('.file-panel__badge')].map((el) => el.textContent?.trim()),
      rowPadding: css(row, 'padding'),
      rowRadius: css(row, 'border-radius'),
      rowFontSize: css(row, 'font-size'),
      rowHeight: rowRect ? Math.round(rowRect.height) : 0,
      rowWidth: rowRect ? Math.round(rowRect.width) : 0,
      checkWidth: cb ? Math.round(box(cb).width) : 0,
      checkHeight: cb ? Math.round(box(cb).height) : 0,
      checkRadius: css(cb, 'border-radius'),
      checkedBackground: checkedBox ? getComputedStyle(checkedBox).backgroundColor : '',
      note: document.querySelector('.file-panel__note')?.textContent?.trim() ?? '',
      pageCounting: /\d+\s*页/.test(document.querySelector('.file-panel')?.textContent ?? ''),
      rows: [...document.querySelectorAll('.file-panel__row')].map((el) => ({
        name: el.querySelector('.file-panel__name')?.textContent?.trim() ?? '',
        checkbox: !!el.querySelector('input[type="checkbox"]'),
        text: el.textContent?.replace(/\s+/g, ' ').trim() ?? '',
      })),
    }
  })

/* ── 断言 ────────────────────────────────────────────── */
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

/* ── 跑 ──────────────────────────────────────────────── */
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
  const page = await browser.newPage({ viewport: { width: 1600, height: 1000 } })
  page.on('console', (msg) => {
    if (msg.type() === 'error') consoleErrors.push(msg.text())
  })
  page.on('pageerror', (error) => consoleErrors.push(String(error)))
  await seed(page)
  await routeApi(page)
  await page.goto(BASE, { waitUntil: 'networkidle' })
  await page.waitForTimeout(500)

  /* 1. 没开原文：资料占满整列，没有常驻占位 */
  const closed = await readSide(page)
  check('没有打开原文时右栏只有资料面板', closed.children.length === 1 && closed.children[0] === 'file-panel', closed.children)
  check('资料面板占满整列', closed.panelRatio > 0.99, closed.panelRatio)
  check('没有「原文」常驻占位', closed.placeholders === 0 && !closed.placeholderText, closed.placeholderText)
  check('表头是资料 + 数量 + 上传', closed.title === '资料' && closed.count === '5' && closed.upload === '上传', [closed.title, closed.count, closed.upload])
  check('分组徽标：向量检索 / 按页读取', closed.badges.join('|') === '向量检索|按页读取', closed.badges)
  check('两组行都有复选框（试卷不再是占位空格）', closed.rows.length === 5 && closed.rows.every((row) => row.checkbox), closed.rows.map((row) => row.checkbox))
  check('行内不再显示切片数 / 「按页」', closed.rows.every((row) => !/切片|按页/.test(row.text)), closed.rows.map((row) => row.text))
  check('不编造页数', !closed.pageCounting, closed.note)
  check('行内边距 6px 8px / 圆角 7px / 字号 12.5px', closed.rowPadding === '6px 8px' && closed.rowRadius === '7px' && closed.rowFontSize === '12.5px', [closed.rowPadding, closed.rowRadius, closed.rowFontSize])
  check('行高 31px（原型 unpadded 6+6 + 19）', Math.abs(closed.rowHeight - 31) <= 1, closed.rowHeight)
  check('复选框 14×14、圆角 4px', closed.checkWidth === 14 && closed.checkHeight === 14 && closed.checkRadius === '4px', [closed.checkWidth, closed.checkHeight, closed.checkRadius])
  check('选中时深色底（自绘，非原生外观）', closed.checkedBackground === 'rgb(31, 35, 40)', closed.checkedBackground)
  check('底部说明照原型', closed.note === '课件参与向量检索；试卷不切块，模型按文件名与页码读取。', closed.note)
  await page.screenshot({ path: path.join(SHOTS, 'right-column-closed.png') })

  /* 2. 悬停一行：移除出现，勾选框与行宽不受影响 */
  await page.hover('.file-panel__row')
  await page.waitForTimeout(200)
  const hover = await page.evaluate(() => {
    const row = document.querySelector('.file-panel__row')
    return {
      remove: row?.querySelector('.file-panel__remove')?.textContent?.trim() ?? '',
      removeOpacity: getComputedStyle(row.querySelector('.file-panel__remove')).opacity,
      checkVisibility: getComputedStyle(row.querySelector('.file-panel__box')).visibility,
      rowWidth: Math.round(row.getBoundingClientRect().width),
    }
  })
  check('「移除」只在悬停时出现', hover.remove === '移除' && hover.removeOpacity === '1', hover)
  check('悬停时勾选框仍在、行宽不跳', hover.checkVisibility === 'visible' && Math.abs(hover.rowWidth - closed.rowWidth) <= 1, [hover.checkVisibility, hover.rowWidth, closed.rowWidth])
  await page.screenshot({ path: path.join(SHOTS, 'right-column-hover.png') })

  /* 2b. 拖右栏手柄：实时变宽，松手落盘，刷新后恢复 */
  const beforeDrag = await page.evaluate(() => {
    const side = document.querySelector('.shell__side')
    const handle = document.querySelector('.shell__handle--side')
    const rect = handle?.getBoundingClientRect()
    return {
      width: Math.round(side.getBoundingClientRect().width),
      handle: !!handle && getComputedStyle(handle).cursor === 'col-resize',
      point: rect ? { x: rect.left, y: Math.round(rect.top + rect.height / 2) } : null,
      stored: localStorage.getItem('layout_side_width'),
    }
  })
  check('右栏有拖拽手柄（默认 430px）', beforeDrag.handle && beforeDrag.width === 430 && beforeDrag.stored === null, beforeDrag)
  await page.mouse.move(beforeDrag.point.x, beforeDrag.point.y)
  await page.mouse.down()
  await page.mouse.move(beforeDrag.point.x - 120, beforeDrag.point.y, { steps: 6 })
  await page.mouse.up()
  await page.waitForTimeout(150)
  const dragged = await page.evaluate(() => ({
    width: Math.round(document.querySelector('.shell__side').getBoundingClientRect().width),
    stored: localStorage.getItem('layout_side_width'),
    valuenow: document.querySelector('.shell__handle--side')?.getAttribute('aria-valuenow'),
  }))
  check('拖右栏手柄向左 120px：宽度实时变宽并落盘', Math.abs(dragged.width - 550) <= 2 && dragged.stored === '550' && dragged.valuenow === '550', dragged)
  await page.screenshot({ path: path.join(SHOTS, 'right-column-dragged.png') })
  await page.reload({ waitUntil: 'networkidle' })
  await page.waitForTimeout(500)
  const restored = await page.evaluate(() => Math.round(document.querySelector('.shell__side').getBoundingClientRect().width))
  check('刷新后恢复拖动后的宽度', Math.abs(restored - 550) <= 2, restored)

  /* 3. 点角标：资料约 40% + 原文 */
  await page.click('a.citation')
  await page.waitForTimeout(600)
  const opened = await readSide(page)
  check('点角标后资料 + 原文两段', opened.children.length === 2 && opened.children[1] === 'source-viewer', opened.children)
  check('资料压到约 40%', Math.abs(opened.panelRatio - 0.4) < 0.02, opened.panelRatio)
  const viewer = await page.evaluate(() => ({
    head: document.querySelector('.source-viewer__head')?.textContent?.replace(/\s+/g, ' ').trim() ?? '',
    page: document.querySelector('.source-viewer__page')?.textContent?.trim() ?? '',
    frameSrc: document.querySelector('.source-viewer__frame')?.getAttribute('src') ?? '',
    closeBorder: getComputedStyle(document.querySelector('.source-viewer__close')).borderTopWidth,
  }))
  check('原文头是文件名 + 第 N 页 + 关闭', viewer.head.includes('实验指导书.pdf') && viewer.page === '第 12 页', viewer)
  check('PDF iframe 带 #page', viewer.frameSrc.includes('#page=12'), viewer.frameSrc.slice(0, 32))
  check('关闭按钮没有原生边框', viewer.closeBorder === '0px', viewer.closeBorder)
  await page.screenshot({ path: path.join(SHOTS, 'right-column-preview.png') })

  /* 4. 关掉原文：回到资料占满 */
  await page.click('.source-viewer__close')
  await page.waitForTimeout(400)
  const closedAgain = await readSide(page)
  check('关闭原文后回到只有资料', closedAgain.children.length === 1 && closedAgain.children[0] === 'file-panel', closedAgain.children)
  check('关闭后资料重新占满整列', closedAgain.panelRatio > 0.99, closedAgain.panelRatio)
  await page.screenshot({ path: path.join(SHOTS, 'right-column-closed-again.png') })

  /* 5. 窄屏：右栏默认隐藏，点角标出抽屉 */
  const narrow = await browser.newPage({ viewport: { width: 1000, height: 900 } })
  narrow.on('console', (msg) => {
    if (msg.type() === 'error') consoleErrors.push(`narrow: ${msg.text()}`)
  })
  narrow.on('pageerror', (error) => consoleErrors.push(`narrow: ${error}`))
  await seed(narrow)
  await routeApi(narrow)
  await narrow.goto(BASE, { waitUntil: 'networkidle' })
  await narrow.waitForTimeout(500)
  const narrowClosed = await narrow.evaluate(() => ({
    side: getComputedStyle(document.querySelector('.shell__side')).display,
    handle: getComputedStyle(document.querySelector('.shell__handle--side')).display,
  }))
  await narrow.click('a.citation')
  await narrow.waitForTimeout(600)
  const narrowOpen = await narrow.evaluate(() => {
    const side = document.querySelector('.shell__side')
    return {
      position: getComputedStyle(side).position,
      width: Math.round(side.getBoundingClientRect().width),
      panelDisplay: getComputedStyle(document.querySelector('.file-panel')).display,
      viewer: !!document.querySelector('.source-viewer__frame'),
    }
  })
  check('窄屏默认不显示右栏', narrowClosed.side === 'none', narrowClosed.side)
  check('窄屏隐藏右栏手柄', narrowClosed.handle === 'none', narrowClosed.handle)
  check('窄屏点角标出 520px 抽屉，只放原文', narrowOpen.position === 'fixed' && narrowOpen.width === 520 && narrowOpen.panelDisplay === 'none' && narrowOpen.viewer, narrowOpen)
  await narrow.screenshot({ path: path.join(SHOTS, 'right-column-narrow-drawer.png') })

  check('浏览器控制台没有报错', consoleErrors.length === 0, consoleErrors.slice(0, 3))
} finally {
  await browser?.close()
  server.kill()
}

if (failures.length > 0) {
  console.error(`\n右栏验收失败 ${failures.length} 项：${failures.join('、')}`)
  process.exit(1)
}
console.log('\n右栏验收全部通过，截图在 docs/prototype/after/')
