// 原型对齐验收：产物区 / 资料统计 / 右栏分组 / 去题目集标签 / 笔记本语义 / 三套主题。
//
// 和 verify-right-column.mjs 同一套做法：vite preview 起临时端口（4182），拦
// /api/** 造数据，在真浏览器里点一遍并量计算样式；任何一条断言不过就以非 0 退出。
// 截图存到 docs/prototype/after/prototype-parity-*.png。
//
// 用法：先在 frontend 下 pnpm build，然后 node scripts/verify-prototype-parity.mjs
import { spawn } from 'node:child_process'
import { mkdirSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'

const HERE = path.dirname(fileURLToPath(import.meta.url))
const FRONTEND = path.resolve(HERE, '..')
const SHOTS = path.resolve(FRONTEND, '..', 'docs', 'prototype', 'after')
const PORT = 4182
const BASE = `http://localhost:${PORT}`

/* ── 造一份和原型同形状的数据 ─────────────────────────── */
const files = [
  { file_id: 'f-1', title: '第10章 事务与并发控制.pdf', doc_type: 'pdf', category: 'material', chunk_count: 48, added_at: '2026-11-20T08:00:00Z', is_enabled: true },
  { file_id: 'f-2', title: '第9章 关系查询处理.pdf', doc_type: 'pdf', category: 'material', chunk_count: 37, added_at: '2026-11-20T08:01:00Z', is_enabled: true },
  { file_id: 'f-3', title: '英文原版 Chapter 10.pdf', doc_type: 'pdf', category: 'material', chunk_count: 52, added_at: '2026-11-20T08:02:00Z', is_enabled: false },
  { file_id: 'f-4', title: '实验指导书.pdf', doc_type: 'pdf', category: 'exam', chunk_count: 0, added_at: '2026-11-20T08:03:00Z' },
  { file_id: 'f-5', title: '2024 期末试卷.pdf', doc_type: 'pdf', category: 'exam', chunk_count: 0, added_at: '2026-11-20T08:04:00Z' },
]

/** 只有试卷的笔记本：用来验证两组空态与统计跟着分类走 */
const examOnlyFiles = [
  { file_id: 'f-6', title: '编译原理 2023 期末.pdf', doc_type: 'pdf', category: 'exam', chunk_count: 0, added_at: '2026-11-21T08:00:00Z' },
]

const messages = {
  'nb-1': [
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
      stages: ['检索文档', '组织回答'],
      selected_tools: ['retrieve_materials'],
    },
  ],
  'nb-2': [
    { role: 'user', content: '编译原理期末有哪些题型？', created_at: '2026-11-22T19:00:00Z', sources: null },
    { role: 'assistant', content: '以试卷里的题型为准。', created_at: '2026-11-22T19:00:20Z', sources: null },
  ],
}

const notebooks = [
  { notebook_id: 'nb-pin', title: '编译原理 · 期末冲刺', created_at: '2026-11-18T08:00:00Z', updated_at: '2026-11-23T21:00:00Z', last_message_at: '2026-11-23T21:00:00Z', file_count: 1, message_count: 2, is_pinned: true, is_archived: false },
  { notebook_id: 'nb-1', title: '数据库系统原理', created_at: '2026-11-20T08:00:00Z', updated_at: '2026-11-24T12:00:00Z', last_message_at: '2026-11-24T12:58:30Z', file_count: files.length, message_count: 2, is_pinned: false, is_archived: false },
  { notebook_id: 'nb-2', title: '操作系统 · 进程调度', created_at: '2026-11-19T08:00:00Z', updated_at: '2026-11-22T19:00:00Z', last_message_at: '2026-11-22T19:00:20Z', file_count: examOnlyFiles.length, message_count: 2, is_pinned: false, is_archived: false },
  { notebook_id: 'nb-old', title: '暑假预习 · 线性代数', created_at: '2026-08-01T08:00:00Z', updated_at: '2026-08-03T19:00:00Z', last_message_at: null, file_count: 0, message_count: 0, is_pinned: false, is_archived: true },
]

function json(route, body) {
  return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) })
}

function detailOf(notebookId) {
  if (notebookId === 'nb-1') {
    return { ...notebooks.find((item) => item.notebook_id === 'nb-1'), files }
  }
  if (notebookId === 'nb-2') {
    return { ...notebooks.find((item) => item.notebook_id === 'nb-2'), files: examOnlyFiles }
  }
  return { ...notebooks.find((item) => item.notebook_id === notebookId), files: [] }
}

async function routeApi(page) {
  await page.route('**/api/**', async (route) => {
    const { pathname } = new URL(route.request().url())
    if (pathname === '/api/notebooks') {
      return json(route, { notebooks })
    }
    const oneMatch = pathname.match(/^\/api\/notebooks\/([^/]+)$/)
    if (oneMatch) {
      return json(route, detailOf(oneMatch[1]))
    }
    const messagesMatch = pathname.match(/^\/api\/notebooks\/([^/]+)\/messages$/)
    if (messagesMatch) {
      return json(route, { messages: messages[messagesMatch[1]] ?? [] })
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

/* ── 断言 ────────────────────────────────────────────── */
const failures = []
function check(name, ok, detail) {
  console.log(`${ok ? '✓' : '✗'} ${name}${ok ? '' : ` —— ${JSON.stringify(detail)}`}`)
  if (!ok) failures.push(name)
}

/* 读主题：变量值 + 三处真实文字 / 边框 / 按钮的对比度 */
const readTheme = (page) =>
  page.evaluate(() => {
    const root = getComputedStyle(document.documentElement)
    const variable = (name) => root.getPropertyValue(name).trim()
    const css = (selector, prop) => {
      const el = document.querySelector(selector)
      return el ? getComputedStyle(el).getPropertyValue(prop) : ''
    }
    const channels = (color) => {
      const nums = color.match(/[\d.]+/g)
      return nums ? nums.slice(0, 3).map(Number) : []
    }
    const luminance = (color) => {
      const [r, g, b] = channels(color).map((value) => {
        const channel = value / 255
        return channel <= 0.03928 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4
      })
      return 0.2126 * r + 0.7152 * g + 0.0722 * b
    }
    const contrast = (foreground, background) => {
      const [a, b] = [luminance(foreground), luminance(background)].sort((x, y) => y - x)
      return (a + 0.05) / (b + 0.05)
    }
    const theme = document.documentElement.dataset.theme ?? ''
    const bodyBg = css('body', 'background-color')
    const surface = css('.shell__top', 'background-color')
    return {
      theme,
      stored: localStorage.getItem('theme_preference'),
      variables: {
        text: variable('--color-text'),
        border: variable('--color-border'),
        accent: variable('--color-accent'),
        link: variable('--color-link'),
        surface: variable('--color-surface'),
      },
      bodyBg,
      surface,
      bodyText: css('body', 'color'),
      mutedText: css('.chat-box__chip', 'color'),
      faintText: css('.file-panel__meta', 'color'),
      border: css('.shell__top', 'border-bottom-color'),
      sendBg: css('.input-bar__send', 'background-color'),
      sendText: css('.input-bar__send', 'color'),
      linkText: css('.msg a.citation', 'color'),
      contrasts: {
        bodyText: contrast(css('body', 'color'), bodyBg),
        mutedText: contrast(css('.chat-box__chip', 'color'), surface),
        faintMeta: contrast(css('.file-panel__meta', 'color'), surface),
        border: contrast(css('.shell__top', 'border-bottom-color'), surface),
        link: contrast(css('.msg a.citation', 'color'), bodyBg),
        send: contrast(css('.input-bar__send', 'color'), css('.input-bar__send', 'background-color')),
      },
    }
  })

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

async function openThemeMenu(page) {
  await page.click('.shell__theme')
  await page.waitForTimeout(120)
}

async function pickTheme(page, label) {
  await openThemeMenu(page)
  await page.getByRole('menuitemradio', { name: label, exact: true }).click()
  await page.waitForTimeout(200)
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
  await page.waitForTimeout(600)

  /* 1. 左栏「产物」区：3 条占位、注明占位、不可点击 */
  const artifacts = await page.$$eval('.artifact-rail__item', (els) =>
    els.map((el) => ({
      name: el.querySelector('.artifact-rail__name-text')?.textContent?.trim() ?? '',
      text: el.textContent?.replace(/\s+/g, ' ').trim() ?? '',
      tag: el.tagName,
      disabled: el.getAttribute('aria-disabled'),
      role: el.getAttribute('role'),
      cursor: getComputedStyle(el).cursor,
      tabIndex: el.tabIndex,
      inRail: !!el.closest('.shell__rail'),
    })),
  )
  check(
    '产物区有 3 条（两个题目集 + 一个视频脚本）',
    artifacts.length === 3 &&
      artifacts.map((item) => item.name).join('|') ===
        '实验三自测 · 题目集|期末模拟 · 题目集|2PL 讲解 · 视频脚本',
    artifacts,
  )
  check('每条都注明「占位」', artifacts.every((item) => item.text.includes('占位')), artifacts.map((item) => item.text))
  check(
    '产物项不可点击（不是 button / a，没有 role，光标不是手型）',
    artifacts.every(
      (item) =>
        item.tag !== 'BUTTON' &&
        item.tag !== 'A' &&
        item.disabled === 'true' &&
        item.role === null &&
        item.cursor === 'default' &&
        item.tabIndex === -1,
    ),
    artifacts,
  )
  check('产物在左栏，不塞进对话区', artifacts.every((item) => item.inRail), artifacts.map((item) => item.inRail))

  const beforeArtifactClick = await page.evaluate(() => ({
    url: location.href,
    title: document.querySelector('.chat-box__title')?.textContent?.trim() ?? '',
  }))
  await page.click('.artifact-rail__item', { force: true })
  await page.waitForTimeout(200)
  const afterArtifactClick = await page.evaluate(() => ({
    url: location.href,
    title: document.querySelector('.chat-box__title')?.textContent?.trim() ?? '',
  }))
  check(
    '点占位项什么都不发生（不跳页、不切对话）',
    beforeArtifactClick.url === afterArtifactClick.url &&
      beforeArtifactClick.title === afterArtifactClick.title,
    [beforeArtifactClick, afterArtifactClick],
  )

  /* 2. 顶部资料统计按分类拆开 */
  const chip = await page.evaluate(() => ({
    text: document.querySelector('.chat-box__chip')?.textContent?.trim() ?? '',
    scope: document.querySelector('.input-bar__scope')?.textContent?.replace(/\s+/g, ' ').trim() ?? '',
    body: document.body.innerText,
  }))
  check('顶部统计是「N 份课件 · M 份试卷」', chip.text === '3 份课件 · 2 份试卷', chip.text)
  check('不再只给「N 份资料」总数', !chip.body.includes('份资料'), chip.body.slice(0, 120))
  check('输入框范围同口径', chip.scope.includes('3 份课件 · 2 份试卷'), chip.scope)

  /* 3. 右栏资料面板：课件 / 试卷两组，各自有勾选框 / 切片数 / 按页 */
  const side = await page.evaluate(() => {
    const groups = [...document.querySelectorAll('.file-panel__group')].map((el) =>
      el.textContent?.replace(/\s+/g, ' ').trim(),
    )
    const rows = [...document.querySelectorAll('.file-panel__row')].map((row) => ({
      name: row.querySelector('.file-panel__name')?.textContent?.trim() ?? '',
      checkbox: !!row.querySelector('input[type="checkbox"]'),
      meta: row.querySelector('.file-panel__meta')?.textContent?.trim() ?? '',
    }))
    return { groups, rows }
  })
  check(
    '资料面板分「课件」「试卷 / 作业」两组',
    side.groups.length === 2 &&
      side.groups[0]?.startsWith('课件') &&
      side.groups[1]?.startsWith('试卷 / 作业'),
    side.groups,
  )
  check(
    '课件行有勾选框与「N 切片」',
    side.rows.slice(0, 3).every((row) => row.checkbox && /^\d+ 切片$/.test(row.meta)),
    side.rows.slice(0, 3),
  )
  check(
    '试卷行没有勾选框、右侧是「按页」',
    side.rows.slice(3).every((row) => !row.checkbox && row.meta === '按页'),
    side.rows.slice(3),
  )

  /* 3b. 切到只有试卷的笔记本：课件组留在原地，显示自己的空态 */
  await page.locator('.notebook-list__item').nth(2).click()
  await page.waitForTimeout(600)
  const examOnly = await page.evaluate(() => ({
    chip: document.querySelector('.chat-box__chip')?.textContent?.trim() ?? '',
    groups: [...document.querySelectorAll('.file-panel__group')].map((el) =>
      el.textContent?.replace(/\s+/g, ' ').trim(),
    ),
    empties: [...document.querySelectorAll('.file-panel__empty')].map((el) =>
      el.textContent?.replace(/\s+/g, ' ').trim(),
    ),
    rows: document.querySelectorAll('.file-panel__row').length,
  }))
  check('统计跟着当前笔记本的分类走（0 份课件 · 1 份试卷）', examOnly.chip === '0 份课件 · 1 份试卷', examOnly.chip)
  check(
    '课件组空时仍保留组标题 + 空态',
    examOnly.groups[0]?.startsWith('课件') &&
      examOnly.empties.some((text) => text.includes('还没有课件')),
    examOnly,
  )
  check(
    '试卷组有内容时不显示空态',
    examOnly.groups[1]?.startsWith('试卷 / 作业') && examOnly.rows === 1,
    examOnly,
  )
  await page.screenshot({ path: path.join(SHOTS, 'prototype-parity-empty-group.png') })

  // 回到主笔记本
  await page.locator('.notebook-list__item').nth(1).click()
  await page.waitForTimeout(600)

  /* 3c. D1：顶栏笔记本切换器与左栏共用同一个 currentNotebookId */
  const switcher = await page.evaluate(() => ({
    title: document.querySelector('.notebook-picker__trigger')?.textContent?.replace(/\s+/g, ' ').trim() ?? '',
    expanded: document.querySelector('.notebook-picker__trigger')?.getAttribute('aria-expanded'),
  }))
  check('顶栏切换器显示当前笔记本标题', switcher.title.includes('数据库系统原理'), switcher)
  await page.click('.notebook-picker__trigger')
  await page.waitForTimeout(200)
  const menu = await page.evaluate(() => ({
    names: [...document.querySelectorAll('.notebook-picker__item-name')].map((el) => el.textContent?.trim()),
    checked: [...document.querySelectorAll('.notebook-picker__item[aria-checked="true"] .notebook-picker__item-name')].map((el) => el.textContent?.trim()),
  }))
  check(
    '下拉列出全部笔记本（含已归档）',
    menu.names.length === 4 &&
      ['数据库系统原理', '操作系统 · 进程调度', '编译原理 · 期末冲刺', '暑假预习 · 线性代数'].every(
        (name) => menu.names.includes(name),
      ),
    menu.names,
  )
  check('下拉里当前笔记本有标记', menu.checked.join('|') === '数据库系统原理', menu.checked)
  await page.screenshot({ path: path.join(SHOTS, 'prototype-parity-topbar-switcher.png') })

  await page.getByRole('menuitemradio', { name: /操作系统 · 进程调度/ }).click()
  await page.waitForTimeout(600)
  const switched = await page.evaluate(() => ({
    picker: document.querySelector('.notebook-picker__trigger')?.textContent?.replace(/\s+/g, ' ').trim() ?? '',
    chatTitle: document.querySelector('.chat-box__title')?.textContent?.trim() ?? '',
    activeRow: document.querySelector('.notebook-list__item--active .notebook-list__item-title')?.textContent?.trim() ?? '',
    stored: localStorage.getItem('notebook_active_id'),
  }))
  check(
    '顶栏选中即切换，且与左栏高亮/本地指针一致（没有第二份当前状态）',
    switched.chatTitle === '操作系统 · 进程调度' &&
      switched.picker.includes('操作系统 · 进程调度') &&
      switched.activeRow === '操作系统 · 进程调度' &&
      switched.stored === 'nb-2',
    switched,
  )

  await page.click('.notebook-picker__trigger')
  await page.waitForTimeout(150)
  await page.getByRole('menuitemradio', { name: /数据库系统原理/ }).click()
  await page.waitForTimeout(600)
  const switchedBack = await page.evaluate(() => ({
    chatTitle: document.querySelector('.chat-box__title')?.textContent?.trim() ?? '',
    stored: localStorage.getItem('notebook_active_id'),
  }))
  check(
    '顶栏能切回原笔记本',
    switchedBack.chatTitle === '数据库系统原理' && switchedBack.stored === 'nb-1',
    switchedBack,
  )

  /* 3d. D2：用户消息左对齐 + 两侧作者行；助手正文占满内容宽度（照原型 .who / .user） */
  const messages = await page.evaluate(() => {
    const list = document.querySelector('.message-list')
    const user = document.querySelector('.msg--user')
    const assistant = document.querySelector('.msg--assistant')
    const userBubble = user?.querySelector('.msg__bubble')
    const answer = assistant?.querySelector('.md-body')
    const userWho = user?.querySelector('.msg__who')
    const assistantWho = assistant?.querySelector('.msg__who')
    const whoStyle = assistantWho ? getComputedStyle(assistantWho) : null
    const nameStyle = assistant.querySelector('.msg__who-name')
      ? getComputedStyle(assistant.querySelector('.msg__who-name'))
      : null
    const listStyle = getComputedStyle(list)
    const listRect = list.getBoundingClientRect()
    const contentLeft =
      listRect.left + parseFloat(listStyle.paddingLeft)
    const contentWidth =
      listRect.width - parseFloat(listStyle.paddingLeft) - parseFloat(listStyle.paddingRight)
    const bubbleRect = userBubble?.getBoundingClientRect()
    const answerRect = answer?.getBoundingClientRect()
    const bubbleStyle = userBubble ? getComputedStyle(userBubble) : null
    return {
      userWho: userWho?.textContent?.replace(/\s+/g, ' ').trim() ?? '',
      userAlign: user ? getComputedStyle(user).alignSelf : '',
      userBubbleLeftGap: bubbleRect ? Math.round(bubbleRect.left - contentLeft) : -1,
      userBubblePadding: bubbleStyle?.padding ?? '',
      userBubbleRadius: bubbleStyle?.borderRadius ?? '',
      userBubbleMaxWidth: bubbleStyle?.maxWidth ?? '',
      assistantWho: assistantWho?.textContent?.replace(/\s+/g, ' ').trim() ?? '',
      assistantMode: assistant.querySelector('.msg__who-mode')?.textContent?.trim() ?? '',
      whoFontSize: whoStyle?.fontSize ?? '',
      whoGap: whoStyle?.gap ?? '',
      whoColor: whoStyle?.color ?? '',
      nameWeight: nameStyle?.fontWeight ?? '',
      answerLeftGap: answerRect ? Math.round(answerRect.left - contentLeft) : -1,
      answerWidth: answerRect ? Math.round(answerRect.width) : 0,
      contentWidth: Math.round(contentWidth),
      bodyText: document.body.innerText,
    }
  })
  check('用户作者行是「我 · HH:MM」', /^我 · \d{1,2}:\d{2}$/.test(messages.userWho), messages.userWho)
  check(
    '用户消息左对齐、气泡贴内容左边缘',
    ['flex-start', 'flow-start'].includes(messages.userAlign) && messages.userBubbleLeftGap === 0,
    [messages.userAlign, messages.userBubbleLeftGap],
  )
  check(
    '用户气泡 9px 13px / 圆角 10px / 最大 92%',
    messages.userBubblePadding === '9px 13px' &&
      messages.userBubbleRadius === '10px' &&
      messages.userBubbleMaxWidth === '92%',
    [messages.userBubblePadding, messages.userBubbleRadius, messages.userBubbleMaxWidth],
  )
  check(
    '助手作者行是「Final Speedrun + 当前模式」',
    messages.assistantWho.startsWith('Final Speedrun') && messages.assistantMode === '日常理解',
    [messages.assistantWho, messages.assistantMode],
  )
  check(
    '作者行照原型：12px / 8px / 名称 600',
    messages.whoFontSize === '12px' && messages.whoGap === '8px' && messages.nameWeight === '600',
    [messages.whoFontSize, messages.whoGap, messages.nameWeight],
  )
  check(
    '助手正文占满内容宽度（与原型同宽）',
    Math.abs(messages.answerLeftGap) <= 1 &&
      Math.abs(messages.answerWidth - messages.contentWidth) <= 1,
    [messages.answerLeftGap, messages.answerWidth, messages.contentWidth],
  )

  /* 3e. 模式文案三处一致：模式菜单 / 消息标签 / 输入框模式胶囊 */
  await page.click('.mode-picker__trigger')
  await page.waitForTimeout(150)
  const modes = await page.evaluate(() => ({
    menu: [...document.querySelectorAll('.mode-picker__item-label')].map((el) => el.textContent?.trim()),
    trigger: document.querySelector('.mode-picker__trigger')?.textContent?.replace(/\s+/g, ' ').trim() ?? '',
    tag: document.querySelector('.msg__mode')?.textContent?.trim() ?? '',
    whoMode: document.querySelector('.msg__who-mode')?.textContent?.trim() ?? '',
    bodyText: document.body.innerText,
  }))
  check(
    '模式菜单三项是「日常理解 / 深度理解 / 考试专注」',
    modes.menu.join('|') === '日常理解|深度理解|考试专注',
    modes.menu,
  )
  check('输入框模式胶囊也是「日常理解」', modes.trigger.includes('日常理解'), modes.trigger)
  check('消息标签与作者行同为「日常理解」', modes.tag === '日常理解' && modes.whoMode === '日常理解', modes)
  check('页面不再出现「日常解释」', !modes.bodyText.includes('日常解释'), modes.bodyText.slice(0, 120))
  await page.getByRole('menuitem', { name: /日常理解/ }).click()
  await page.waitForTimeout(150)

  /* 4. 顶部不再有「题目集」标签条，对话区只有对话 */
  const tabs = await page.evaluate(() => ({
    tabStrip: !!document.querySelector('.shell__tabs'),
    tabs: document.querySelectorAll('.shell__tab').length,
    chatHeader: document.querySelector('.chat-box__header')?.innerText ?? '',
    chatBox: !!document.querySelector('.chat-box'),
    bodyText: document.body.innerText,
    artifactTitles: [...document.querySelectorAll('.artifact-rail__name-text')].map((el) =>
      el.textContent?.trim(),
    ),
  }))
  check('顶部没有「对话 | 题目集」标签条', !tabs.tabStrip && tabs.tabs === 0, [tabs.tabStrip, tabs.tabs])
  check('对话区顶部没有「题目集」字样', !tabs.chatHeader.includes('题目集'), tabs.chatHeader)
  check('对话区只有对话本身', tabs.chatBox, tabs.chatBox)
  check('题目集只作为左栏产物出现', tabs.artifactTitles.includes('实验三自测 · 题目集'), tabs.artifactTitles)

  /* 5. 全站不再出现「会话」字样，代码里也没有 session-list 这类命名 */
  const legacy = await page.evaluate(() => ({
    word: '\u4f1a\u8bdd',
    text: document.body.innerText,
    sessionClasses: [...document.querySelectorAll('[class*="session"]')].map((el) => el.className),
  }))
  check('页面文字里没有「会话」', !legacy.text.includes(legacy.word), legacy.text.slice(0, 200))
  check('DOM 里没有 session-list 这类旧命名', legacy.sessionClasses.length === 0, legacy.sessionClasses)

  /* 6. 三套主题：默认冷白、可切换、刷新后保持、三套都读得清 */
  const crisp = await readTheme(page)
  check('默认主题是冷白', crisp.theme === 'crisp', crisp.theme)
  await page.mouse.move(760, 900)
  await page.waitForTimeout(150)
  await page.screenshot({ path: path.join(SHOTS, 'prototype-parity-cold.png') })
  await page.locator('.message-list').screenshot({
    path: path.join(SHOTS, 'prototype-parity-messages-cold.png'),
  })

  await openThemeMenu(page)
  check(
    '顶栏有主题切换入口（三个选项）',
    (await page.$$('.theme__item')).length === 3,
    await page.$$eval('.theme__item', (els) => els.map((el) => el.textContent?.trim())),
  )
  await page.screenshot({ path: path.join(SHOTS, 'prototype-parity-theme-menu.png') })
  await page.getByRole('menuitemradio', { name: '墨夜', exact: true }).click()
  await page.waitForTimeout(200)
  const ink = await readTheme(page)
  check('顶栏可切到墨夜，并写 localStorage', ink.theme === 'ink' && ink.stored === 'ink', ink)
  await page.mouse.move(760, 900)
  await page.waitForTimeout(150)
  await page.screenshot({ path: path.join(SHOTS, 'prototype-parity-ink.png') })
  await page.locator('.message-list').screenshot({
    path: path.join(SHOTS, 'prototype-parity-messages-ink.png'),
  })

  await pickTheme(page, '纸墨')
  const paper = await readTheme(page)
  check('顶栏可切到纸墨，并写 localStorage', paper.theme === 'paper' && paper.stored === 'paper', paper)
  await page.mouse.move(760, 900)
  await page.waitForTimeout(150)
  await page.screenshot({ path: path.join(SHOTS, 'prototype-parity-paper.png') })
  await page.locator('.message-list').screenshot({
    path: path.join(SHOTS, 'prototype-parity-messages-paper.png'),
  })

  const variants = [crisp, ink, paper]
  check(
    '三套主题换的是整套变量（文字/边框/强调色都不同）',
    new Set(variants.map((theme) => JSON.stringify(theme.variables))).size === 3,
    variants.map((theme) => theme.variables),
  )
  for (const theme of variants) {
    const name = theme.theme
    check(`[${name}] 正文对比度 ≥ 7`, theme.contrasts.bodyText >= 7, theme.contrasts.bodyText)
    check(`[${name}] 次要文字对比度 ≥ 4.5`, theme.contrasts.mutedText >= 4.5, theme.contrasts.mutedText)
    check(`[${name}] 行内元信息对比度 ≥ 2.5`, theme.contrasts.faintMeta >= 2.5, theme.contrasts.faintMeta)
    check(`[${name}] 边框与底色可区分`, theme.contrasts.border >= 1.15, theme.contrasts.border)
    check(`[${name}] 引用链接对比度 ≥ 4.5`, theme.contrasts.link >= 4.5, theme.contrasts.link)
    check(`[${name}] 主按钮文字对比度 ≥ 4.5`, theme.contrasts.send >= 4.5, theme.contrasts.send)
  }

  // 刷新后仍是纸墨：偏好落在 localStorage，不靠组件内存
  await page.reload({ waitUntil: 'networkidle' })
  await page.waitForTimeout(600)
  const reloaded = await readTheme(page)
  check('刷新后仍是上次选的主题', reloaded.theme === 'paper' && reloaded.stored === 'paper', reloaded)

  // 产物区单独留一张：左栏整块的细节看得清
  await page.locator('.shell__rail').screenshot({
    path: path.join(SHOTS, 'prototype-parity-artifacts.png'),
  })

  check('浏览器控制台没有报错', consoleErrors.length === 0, consoleErrors.slice(0, 3))
} finally {
  await browser?.close()
  server.kill()
}

if (failures.length > 0) {
  console.error(`\n原型对齐验收失败 ${failures.length} 项：${failures.join('、')}`)
  process.exit(1)
}
console.log('\n原型对齐验收全部通过，截图在 docs/prototype/after/')
