/**
 * 07 · 响应式：320px / 390px / 200% 缩放（等价 CSS 视口 720×450）。
 * 只测量横向溢出、元素重叠与关键控件可见性，不改任何样式。
 */
import {
  BASE,
  launch,
  loadJson,
  login,
  record,
  saveJson,
  shot,
  sleep,
} from './review-tester2-lib.mjs'

const state = loadJson('state.json')
const a = await login(state.userA.username, state.password)
state.userA.access_token = a.access_token
saveJson('state.json', state)

const storageState = {
  cookies: [],
  origins: [
    {
      origin: BASE,
      localStorage: [
        { name: 'access_token', value: a.access_token },
        { name: 'refresh_token', value: a.refresh_token },
        { name: 'username', value: state.userA.username },
      ],
    },
  ],
}

const VIEWPORTS = [
  { id: 'w320', width: 320, height: 640, label: '320×640' },
  { id: 'w390', width: 390, height: 844, label: '390×844' },
  { id: 'zoom200', width: 720, height: 450, label: '720×450（1440 屏 200% 缩放）' },
]

function measureScript() {
  const vw = window.innerWidth
  const doc = document.documentElement
  const body = document.body
  const overflow = Math.max(doc.scrollWidth, body.scrollWidth) - vw
  const offenders = []
  for (const el of Array.from(document.querySelectorAll('body *'))) {
    const style = getComputedStyle(el)
    if (style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) continue
    const r = el.getBoundingClientRect()
    if (r.width === 0 || r.height === 0) continue
    if (r.right > vw + 1 || r.left < -1) {
      const cls = typeof el.className === 'string' ? el.className.split(/\s+/).slice(0, 3).join('.') : ''
      offenders.push({
        tag: el.tagName.toLowerCase(),
        cls,
        left: Math.round(r.left),
        right: Math.round(r.right),
        w: Math.round(r.width),
      })
      if (offenders.length >= 20) break
    }
  }
  return {
    vw,
    innerHeight: window.innerHeight,
    scrollWidth: doc.scrollWidth,
    bodyScrollWidth: body.scrollWidth,
    overflow,
    offenders,
  }
}

const { browser } = await launch()
for (const vp of VIEWPORTS) {
  const ctx = await browser.newContext({
    viewport: { width: vp.width, height: vp.height },
    deviceScaleFactor: 1,
    locale: 'zh-CN',
    timezoneId: 'Asia/Shanghai',
    storageState,
  })
  const page = await ctx.newPage()
  const errors = []
  page.on('pageerror', (e) => errors.push(String(e).slice(0, 200)))

  // 首页
  await page.goto(BASE, { waitUntil: 'domcontentloaded' })
  await page.locator('button.notebooks-home__primary').first().waitFor({ timeout: 20000 }).catch(() => {})
  await sleep(1000)
  const home = await page.evaluate(measureScript)
  await page.screenshot({ path: `E:/code/final-speedrun/frontend/shots/review-tester2/K-${vp.id}-home.png` })
  const homeOk = home.overflow <= 0
  record(homeOk ? 'ok' : 'confirmed', `K-${vp.id}-home`, {
    title: `响应式 ${vp.label}：笔记本列表页横向溢出`,
    expected: 'scrollWidth ≤ innerWidth（无横向滚动）',
    actual: `overflow=${home.overflow}px offenders=${JSON.stringify(home.offenders)}`,
    severity: homeOk ? 'N/A' : home.overflow <= 8 ? '轻微' : '一般',
    evidence: home,
  })

  // 工作区
  const card = page.locator('.notebook-card__open').filter({ hasText: 'A-对话与时间' }).first()
  await card.click().catch(() => {})
  await page.getByRole('button', { name: '← 返回笔记本' }).waitFor({ timeout: 15000 }).catch(() => {})
  await sleep(1500)
  const ws = await page.evaluate(measureScript)
  const layout = await page.evaluate(() => {
    const q = (s) => document.querySelector(s)
    const rect = (el) => (el ? el.getBoundingClientRect() : null)
    const sidebar = rect(q('.workspace__sidebar'))
    const chat = rect(q('.workspace__chat'))
    const header = rect(q('.workspace__header'))
    const title = rect(q('.workspace__title'))
    const count = rect(q('.workspace__count'))
    const back = rect(q('.workspace__back'))
    return {
      sidebar: sidebar && { top: sidebar.top, bottom: sidebar.bottom, left: sidebar.left, right: sidebar.right, w: sidebar.width, h: sidebar.height },
      chat: chat && { top: chat.top, bottom: chat.bottom, left: chat.left, right: chat.right, w: chat.width, h: chat.height },
      header: header && { top: header.top, bottom: header.bottom },
      title: title && { left: title.left, right: title.right, w: title.width },
      count: count && { left: count.left, right: count.right },
      back: back && { left: back.left, right: back.right },
      fileItems: document.querySelectorAll('.file-panel__item').length,
      messages: document.querySelectorAll('.msg').length,
      inputVisible: !!q('.input-bar__textarea'),
      headerOverlap: !!(title && count && title.right > count.left + 1),
      chatOverlapSidebar: !!(sidebar && chat && chat.top < sidebar.bottom - 2),
    }
  })
  await page.screenshot({ path: `E:/code/final-speedrun/frontend/shots/review-tester2/K-${vp.id}-workspace.png` })
  const wsOk = ws.overflow <= 0 && layout.inputVisible && !layout.headerOverlap && !layout.chatOverlapSidebar
  record(wsOk ? 'ok' : 'confirmed', `K-${vp.id}-workspace`, {
    title: `响应式 ${vp.label}：工作区横向溢出/元素重叠`,
    expected: '无横向溢出；标题与文件数不重叠；侧栏与对话区不重叠；输入框可见',
    actual: `overflow=${ws.overflow} offenders=${JSON.stringify(ws.offenders)} headerOverlap=${layout.headerOverlap} chatOverlapSidebar=${layout.chatOverlapSidebar} input=${layout.inputVisible} sidebar=${JSON.stringify(layout.sidebar)} chat=${JSON.stringify(layout.chat)}`,
    severity: wsOk ? 'N/A' : '一般',
    evidence: { measure: ws, layout, errors },
  })
  await ctx.close()
}

// 登录页在 320px 的溢出
{
  const ctx = await browser.newContext({ viewport: { width: 320, height: 640 }, locale: 'zh-CN', timezoneId: 'Asia/Shanghai' })
  const page = await ctx.newPage()
  await page.goto(BASE, { waitUntil: 'domcontentloaded' })
  await page.getByRole('button', { name: '登录' }).first().waitFor({ timeout: 15000 }).catch(() => {})
  await sleep(600)
  const m = await page.evaluate(measureScript)
  await page.screenshot({ path: 'E:/code/final-speedrun/frontend/shots/review-tester2/K-w320-login.png' })
  record(m.overflow <= 0 ? 'ok' : 'confirmed', 'K-w320-login', {
    title: '响应式 320×640：登录页横向溢出',
    expected: '无横向滚动',
    actual: `overflow=${m.overflow} offenders=${JSON.stringify(m.offenders)}`,
    severity: m.overflow <= 0 ? 'N/A' : '一般',
    evidence: m,
  })
  await ctx.close()
}

await browser.close()
console.log('DONE responsive')
