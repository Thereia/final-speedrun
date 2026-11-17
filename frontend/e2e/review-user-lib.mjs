import { chromium } from 'playwright'
import fs from 'node:fs'
import path from 'node:path'

/**
 * 新用户走查公共工具：截图、计时、页面文本抓取、控制台/网络异常记录。
 * 只做「观察」，不注入样式、不改 DOM，尽量贴近普通浏览器用户看到的样子。
 */
export const BASE = process.env.BASE || 'http://localhost:5173'
export const SHOT_DIR = 'E:/code/final-speedrun/frontend/shots/review-user'
export const DATA_DIR = path.join(SHOT_DIR, '_data')
export const STATE = path.join(DATA_DIR, 'auth.json')
fs.mkdirSync(SHOT_DIR, { recursive: true })
fs.mkdirSync(DATA_DIR, { recursive: true })

export function shotPath(name) {
  return path.join(SHOT_DIR, name.endsWith('.png') ? name : `${name}.png`)
}

export async function launch({ storageState } = {}) {
  const browser = await chromium.launch()
  const ctx = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    deviceScaleFactor: 1,
    locale: 'zh-CN',
    ...(storageState ? { storageState } : {}),
  })
  const page = await ctx.newPage()
  const log = { console: [], pageerror: [], requests: [] }
  page.on('console', (m) => {
    if (m.type() === 'error' || m.type() === 'warning') log.console.push(`${m.type()}: ${m.text()}`)
  })
  page.on('pageerror', (e) => log.pageerror.push(String(e).slice(0, 400)))
  page.on('requestfailed', (r) => log.requests.push(`FAILED ${r.method()} ${r.url()} ${r.failure()?.errorText}`))
  page.on('response', (r) => {
    if (r.url().includes('/api/') && r.status() >= 400) log.requests.push(`${r.status()} ${r.request().method()} ${r.url()}`)
  })
  return { browser, ctx, page, log }
}

export function timer() {
  const t0 = Date.now()
  return {
    t0,
    elapsed: () => Number(((Date.now() - t0) / 1000).toFixed(2)),
    ms: () => Date.now() - t0,
  }
}

export async function shot(page, name, { fullPage = false } = {}) {
  const p = shotPath(name)
  await page.screenshot({ path: p, fullPage })
  return name.endsWith('.png') ? name : `${name}.png`
}

/** 页面上用户实际能看到的文字，按块抓，带标签名，用来判断「这网站是干啥的」 */
export async function visibleSnapshot(page) {
  return page.evaluate(() => {
    const isVisible = (el) => {
      const r = el.getBoundingClientRect()
      const s = getComputedStyle(el)
      return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none' && r.bottom > -50
    }
    const out = []
    const walk = (root) => {
      for (const el of root.querySelectorAll('*')) {
        if (!isVisible(el)) continue
        const tag = el.tagName.toLowerCase()
        if (['script', 'style', 'svg', 'path', 'g'].includes(tag)) continue
        const direct = [...el.childNodes]
          .filter((n) => n.nodeType === 3)
          .map((n) => n.textContent.trim())
          .join(' ')
          .trim()
        if (direct) out.push(`<${tag}${el.className && typeof el.className === 'string' ? ` class="${el.className.slice(0, 60)}"` : ''}> ${direct.slice(0, 200)}`)
      }
    }
    walk(document.body)
    return {
      title: document.title,
      url: location.href,
      headings: [...document.querySelectorAll('h1,h2,h3')].filter(isVisible).map((e) => e.textContent.trim()).slice(0, 20),
      buttons: [...document.querySelectorAll('button,a[role="button"],[type="submit"]')].filter(isVisible).map((e) => (e.innerText || e.value || e.getAttribute('aria-label') || '').trim()).filter(Boolean).slice(0, 30),
      inputs: [...document.querySelectorAll('input,textarea,select')].filter(isVisible).map((e) => ({
        tag: e.tagName.toLowerCase(),
        type: e.getAttribute('type'),
        placeholder: e.getAttribute('placeholder'),
        name: e.getAttribute('name') || e.id || null,
        required: e.hasAttribute('required'),
      })),
      links: [...document.querySelectorAll('a[href]')].filter(isVisible).map((e) => `${e.textContent.trim()} -> ${e.getAttribute('href')}`).slice(0, 20),
      text: out.slice(0, 120),
      bodyText: (document.body.innerText || '').slice(0, 3000),
    }
  })
}

export function saveJson(name, obj) {
  const p = path.join(DATA_DIR, name)
  fs.writeFileSync(p, JSON.stringify(obj, null, 2), 'utf8')
  return p
}

/** 走登录表单，用已有账号登录（token 15 分钟就过期，得反复登录） */
export async function login(page, username, password) {
  const t0 = Date.now()
  await page.getByRole('tab', { name: '登录' }).click().catch(() => {})
  await page.locator('input[type="text"]').first().fill(username)
  await page.locator('input[type="password"]').first().fill(password)
  await page.locator('button[type="submit"]').click()
  await page.waitForFunction(() => !document.querySelector('.login__form'), { timeout: 15000 }).catch(() => {})
  await page.waitForTimeout(800)
  return Date.now() - t0
}

/** 进入指定笔记本（若已在其内部则直接返回） */
export async function openNotebook(page, title) {
  await page.waitForTimeout(600)
  const inWs = (await page.locator('.input-bar textarea, textarea').count()) > 0
  if (inWs) return true
  const card = page.getByText(title, { exact: true }).first()
  if (await card.count()) {
    await card.click()
    await page.waitForTimeout(1500)
    return true
  }
  return false
}

export function report(...args) {
  console.log(...args)
}
