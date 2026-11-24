// UI 微调验收：资料行去元信息 / 试卷可勾选 / 主题单击循环 / 顶栏去笔记本下拉 / 左右栏可拖。
//
// 与前几个 verify 脚本同一套做法：vite preview 起 4186，拦 /api/** 造假后端，
// 在真浏览器里点一遍、拖一遍并量计算样式；控制台一报错就算失败。
// 截图存到 docs/prototype/after/ui-tweaks-*.png。
//
// 用法：先在 frontend 下 pnpm build，然后 node scripts/verify-ui-tweaks.mjs
import { spawn } from 'node:child_process'
import { mkdirSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'

const HERE = path.dirname(fileURLToPath(import.meta.url))
const FRONTEND = path.resolve(HERE, '..')
const SHOTS = path.resolve(FRONTEND, '..', 'docs', 'prototype', 'after')
const PORT = 4186
const BASE = `http://localhost:${PORT}`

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

async function openPage(browser, width, height) {
  const page = await browser.newPage({ viewport: { width, height }, deviceScaleFactor: 1 })
  const errors = []
  page.on('console', (msg) => {
    if (msg.type() === 'error') errors.push(msg.text())
  })
  page.on('pageerror', (error) => errors.push(String(error)))
  await seed(page)
  await routeApi(page)
  await page.goto(BASE, { waitUntil: 'networkidle' })
  await page.waitForTimeout(500)
  return { page, errors }
}

async function drag(page, selector, dx) {
  const point = await page.$eval(selector, (el) => {
    const rect = el.getBoundingClientRect()
    return { x: rect.left, y: Math.round(rect.top + rect.height / 2) }
  })
  await page.mouse.move(point.x, point.y)
  await page.mouse.down()
  await page.mouse.move(point.x + dx, point.y, { steps: 8 })
  await page.mouse.up()
  await page.waitForTimeout(200)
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
  const { page, errors } = await openPage(browser, 1600, 1000)

  /* 1. 资料行：两组都有勾选框，行内没有切片数 / 页数；顶栏没有笔记本下拉 */
  const panel = await page.evaluate(() => {
    const rows = [...document.querySelectorAll('.file-panel__row')].map((row) => ({
      name: row.querySelector('.file-panel__name')?.textContent?.trim() ?? '',
      checkbox: !!row.querySelector('input[type="checkbox"]'),
      text: row.textContent?.replace(/\s+/g, ' ').trim() ?? '',
    }))
    return {
      rows,
      picker: !!document.querySelector('.notebook-picker, .nb-trigger'),
      slice: /\d+\s*切片/.test(document.querySelector('.file-panel')?.textContent ?? ''),
      pageMeta: /\d+\s*页|按页/.test(rows.map((row) => row.text).join('|')),
      themeTitle: document.querySelector('.shell__theme')?.getAttribute('title') ?? '',
      themeMenus: document.querySelectorAll('.theme__menu, .theme__item').length,
    }
  })
  const materialNames = panel.rows.slice(0, 3).map((row) => row.name)
  check('顶栏没有笔记本下拉', !panel.picker, panel.picker)
  check('资料行不显示切片数', !panel.slice, panel.slice)
  check('资料行不显示「按页」/页数元信息', !panel.pageMeta, panel.rows.map((row) => row.text))
  check('两类行都有复选框（共 5 个）', panel.rows.length === 5 && panel.rows.every((row) => row.checkbox), panel.rows)
  check(
    '课件行只剩文件名',
    materialNames.join('|') ===
      '第10章 事务与并发控制.pdf|第9章 关系查询处理.pdf|英文原版 Chapter 10.pdf',
    materialNames,
  )
  check('主题按钮写明当前主题且没有菜单', panel.themeTitle === '当前：冷白，点击切换' && panel.themeMenus === 0, [panel.themeTitle, panel.themeMenus])
  await page.screenshot({ path: path.join(SHOTS, 'ui-tweaks-columns-default.png') })

  /* 2. 左栏拖宽 100、右栏拖宽 160：实时变宽，松手落盘 */
  await drag(page, '.shell__handle--rail', 100)
  await drag(page, '.shell__handle--side', -160)
  const dragged = await page.evaluate(() => ({
    rail: Math.round(document.querySelector('.shell__rail').getBoundingClientRect().width),
    side: Math.round(document.querySelector('.shell__side').getBoundingClientRect().width),
    railStored: localStorage.getItem('layout_rail_width'),
    sideStored: localStorage.getItem('layout_side_width'),
    railValue: document.querySelector('.shell__handle--rail')?.getAttribute('aria-valuenow'),
    sideValue: document.querySelector('.shell__handle--side')?.getAttribute('aria-valuenow'),
  }))
  check('拖左栏手柄后左栏 364px 并落盘', Math.abs(dragged.rail - 364) <= 2 && dragged.railStored === '364' && dragged.railValue === '364', dragged)
  check('拖右栏手柄后右栏 590px 并落盘', Math.abs(dragged.side - 590) <= 2 && dragged.sideStored === '590' && dragged.sideValue === '590', dragged)
  await page.screenshot({ path: path.join(SHOTS, 'ui-tweaks-columns-dragged.png') })

  await page.reload({ waitUntil: 'networkidle' })
  await page.waitForTimeout(500)
  const restored = await page.evaluate(() => ({
    rail: Math.round(document.querySelector('.shell__rail').getBoundingClientRect().width),
    side: Math.round(document.querySelector('.shell__side').getBoundingClientRect().width),
  }))
  check('刷新后恢复两栏宽度', Math.abs(restored.rail - 364) <= 2 && Math.abs(restored.side - 590) <= 2, restored)

  /* 3. 主题单击循环：冷白 → 墨夜 → 纸墨，按钮文案跟着走 */
  await page.screenshot({ path: path.join(SHOTS, 'ui-tweaks-theme-crisp.png') })
  await page.click('.shell__theme')
  await page.waitForTimeout(250)
  const ink = await page.evaluate(() => ({
    theme: document.documentElement.dataset.theme,
    stored: localStorage.getItem('theme_preference'),
    title: document.querySelector('.shell__theme')?.getAttribute('title') ?? '',
    menus: document.querySelectorAll('.theme__menu, .theme__item').length,
  }))
  check('第一下：墨夜 + 写 localStorage + 按钮文案', ink.theme === 'ink' && ink.stored === 'ink' && ink.title === '当前：墨夜，点击切换' && ink.menus === 0, ink)
  await page.screenshot({ path: path.join(SHOTS, 'ui-tweaks-theme-ink.png') })

  await page.click('.shell__theme')
  await page.waitForTimeout(250)
  const paper = await page.evaluate(() => ({
    theme: document.documentElement.dataset.theme,
    stored: localStorage.getItem('theme_preference'),
    title: document.querySelector('.shell__theme')?.getAttribute('title') ?? '',
  }))
  check('第二下：纸墨 + 写 localStorage + 按钮文案', paper.theme === 'paper' && paper.stored === 'paper' && paper.title === '当前：纸墨，点击切换', paper)
  await page.screenshot({ path: path.join(SHOTS, 'ui-tweaks-theme-paper.png') })

  await page.click('.shell__theme')
  await page.waitForTimeout(250)
  const crisp = await page.evaluate(() => ({
    theme: document.documentElement.dataset.theme,
    title: document.querySelector('.shell__theme')?.getAttribute('title') ?? '',
  }))
  check('第三下回到冷白（循环）', crisp.theme === 'crisp' && crisp.title === '当前：冷白，点击切换', crisp)

  /* 4. 折叠右栏：右栏手柄消失，对话区占回来 */
  const beforeCollapse = await page.evaluate(() => Math.round(document.querySelector('.shell__main').getBoundingClientRect().width))
  await page.click('.shell__collapse')
  await page.waitForTimeout(250)
  const collapsed = await page.evaluate(() => ({
    side: getComputedStyle(document.querySelector('.shell__side')).display,
    handle: !!document.querySelector('.shell__handle--side'),
    main: Math.round(document.querySelector('.shell__main').getBoundingClientRect().width),
  }))
  check('折叠右栏后右栏与手柄都消失、对话变宽', collapsed.side === 'none' && !collapsed.handle && collapsed.main > beforeCollapse, [beforeCollapse, collapsed])
  await page.screenshot({ path: path.join(SHOTS, 'ui-tweaks-collapsed.png') })

  /* 5. 窄屏断点：≤1200 右栏与右手柄隐藏；≤900 左栏与左手柄隐藏 */
  const wide = await openPage(browser, 1000, 900)
  const narrow1200 = await wide.page.evaluate(() => {
    const body = getComputedStyle(document.querySelector('.shell__body'))
    return {
      side: getComputedStyle(document.querySelector('.shell__side')).display,
      sideHandle: getComputedStyle(document.querySelector('.shell__handle--side')).display,
      railHandle: getComputedStyle(document.querySelector('.shell__handle--rail')).display,
      rail: getComputedStyle(document.querySelector('.shell__rail')).display,
      columns: body.gridTemplateColumns,
      main: Math.round(document.querySelector('.shell__main').getBoundingClientRect().width),
    }
  })
  check('≤1200：右栏与右手柄隐藏，左栏手柄还在', narrow1200.side === 'none' && narrow1200.sideHandle === 'none' && narrow1200.railHandle !== 'none' && narrow1200.rail !== 'none', narrow1200)
  check('≤1200：对话区仍有宽度，布局不被撑坏', narrow1200.main > 400 && narrow1200.columns.split(' ').length === 3, narrow1200)
  await wide.page.screenshot({ path: path.join(SHOTS, 'ui-tweaks-narrow-1000.png') })

  const compact = await openPage(browser, 880, 900)
  const narrow900 = await compact.page.evaluate(() => {
    const body = getComputedStyle(document.querySelector('.shell__body'))
    return {
      rail: getComputedStyle(document.querySelector('.shell__rail')).display,
      railHandle: getComputedStyle(document.querySelector('.shell__handle--rail')).display,
      side: getComputedStyle(document.querySelector('.shell__side')).display,
      columns: body.gridTemplateColumns,
      main: Math.round(document.querySelector('.shell__main').getBoundingClientRect().width),
      viewport: window.innerWidth,
    }
  })
  check('≤900：左栏与两只手柄都隐藏', narrow900.rail === 'none' && narrow900.railHandle === 'none' && narrow900.side === 'none', narrow900)
  check('≤900：对话区铺满视口', Math.abs(narrow900.main - narrow900.viewport) <= 2 && narrow900.columns.split(' ').length === 1, narrow900)
  await compact.page.screenshot({ path: path.join(SHOTS, 'ui-tweaks-narrow-880.png') })

  consoleErrors.push(...errors, ...wide.errors, ...compact.errors)
  check('浏览器控制台没有报错', consoleErrors.length === 0, consoleErrors.slice(0, 3))
} finally {
  await browser?.close()
  server.kill()
}

if (failures.length > 0) {
  console.error(`\nUI 微调验收失败 ${failures.length} 项：${failures.join('、')}`)
  process.exit(1)
}
console.log('\nUI 微调验收全部通过，截图在 docs/prototype/after/ui-tweaks-*.png')
