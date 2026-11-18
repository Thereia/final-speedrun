import { chromium } from 'playwright'
import fs from 'node:fs'
import path from 'node:path'

/**
 * 第二位陌生用户走查工具（review-user2）。
 * 只观察、不注入 DOM 样式，尽量还原普通浏览器用户所见。
 * 与 review-user-lib.mjs 刻意分开：这是一次独立评估，不沿用上一轮的结论与命名。
 */
export const BASE = process.env.BASE || 'http://localhost:5173'
export const SHOT_DIR = 'E:/code/final-speedrun/frontend/shots/review-user2'
export const DATA_DIR = path.join(SHOT_DIR, '_data')
export const STATE = path.join(DATA_DIR, 'auth2.json')
fs.mkdirSync(SHOT_DIR, { recursive: true })
fs.mkdirSync(DATA_DIR, { recursive: true })

export const USER = 'reviewuser2_cs'
export const PASS = 'ReviewUser2!2026'

export function shotPath(name) {
  return path.join(SHOT_DIR, name.endsWith('.png') ? name : `${name}.png`)
}

export async function launch({ storageState, viewport, hasTouch } = {}) {
  const browser = await chromium.launch()
  const ctx = await browser.newContext({
    viewport: viewport || { width: 1440, height: 900 },
    deviceScaleFactor: 1,
    locale: 'zh-CN',
    ...(hasTouch ? { hasTouch: true, isMobile: true } : {}),
    ...(storageState ? { storageState } : {}),
  })
  const page = await ctx.newPage()
  const log = { console: [], pageerror: [], api: [] }
  page.on('console', (m) => {
    if (m.type() === 'error' || m.type() === 'warning') log.console.push(`${m.type()}: ${m.text()}`)
  })
  page.on('pageerror', (e) => log.pageerror.push(String(e).slice(0, 500)))
  page.on('response', (r) => {
    if (r.url().includes('/api/')) log.api.push(`${r.status()} ${r.request().method()} ${r.url()}`)
  })
  return { browser, ctx, page, log }
}

export function timer() {
  const t0 = Date.now()
  return {
    t0,
    ms: () => Date.now() - t0,
    elapsed: () => Number(((Date.now() - t0) / 1000).toFixed(2)),
  }
}

export async function shot(page, name, { fullPage = false, clip } = {}) {
  const p = shotPath(name)
  await page.screenshot({ path: p, fullPage, ...(clip ? { clip } : {}) })
  return name.endsWith('.png') ? name : `${name}.png`
}

/** 页面文字、按钮、输入框、可点区域、字号与配色，用于评价信息密度与可发现性 */
export async function snapshot(page) {
  return page.evaluate(() => {
    const vis = (el) => {
      const r = el.getBoundingClientRect()
      const s = getComputedStyle(el)
      return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none' && r.bottom > -100
    }
    const short = (t, n = 160) => (t || '').replace(/\s+/g, ' ').trim().slice(0, n)
    const css = (el) => {
      const s = getComputedStyle(el)
      return `${s.fontSize}/${s.color}`
    }
    return {
      title: document.title,
      url: location.href,
      bodyText: document.body.innerText.slice(0, 6000),
      headings: [...document.querySelectorAll('h1,h2,h3,h4')].filter(vis).map((e) => `${e.tagName} ${short(e.innerText)} ${css(e)}`).slice(0, 30),
      buttons: [...document.querySelectorAll('button,a,[role="button"],[role="tab"]')].filter(vis).map((e) => {
        const r = e.getBoundingClientRect()
        return `${short(e.innerText || e.getAttribute('aria-label') || e.getAttribute('title') || '', 60)} [${Math.round(r.width)}x${Math.round(r.height)}]`
      }).slice(0, 60),
      inputs: [...document.querySelectorAll('input,textarea,select')].filter(vis).map((e) => `${e.tagName.toLowerCase()} type=${e.getAttribute('type')} placeholder=${e.getAttribute('placeholder')} aria=${e.getAttribute('aria-label')}`),
      icons: [...document.querySelectorAll('svg')].filter(vis).map((e) => {
        const r = e.getBoundingClientRect()
        return `svg ${Math.round(r.width)}x${Math.round(r.height)}`
      }).slice(0, 40),
      fontSizes: [...new Set([...document.querySelectorAll('p,span,div,button,label,li,td')].filter(vis).map((e) => getComputedStyle(e).fontSize))].sort(),
      colorScheme: getComputedStyle(document.documentElement).colorScheme,
      docHeight: document.documentElement.scrollHeight,
      viewport: { w: innerWidth, h: innerHeight },
      scrollWidth: document.documentElement.scrollWidth,
    }
  })
}

export function saveJson(name, obj) {
  const p = path.join(DATA_DIR, name)
  fs.writeFileSync(p, JSON.stringify(obj, null, 2), 'utf8')
  return p
}

export async function register(page) {
  await page.getByRole('tab', { name: '注册' }).click()
  await page.locator('input[type="text"]').first().fill(USER)
  await page.locator('input[type="password"]').first().fill(PASS)
  await page.locator('button[type="submit"]').click()
}

export async function login(page) {
  await page.getByRole('tab', { name: '登录' }).click().catch(() => {})
  await page.locator('input[type="text"]').first().fill(USER)
  await page.locator('input[type="password"]').first().fill(PASS)
  await page.locator('button[type="submit"]').click()
  await page.waitForFunction(() => !document.querySelector('.login__form'), { timeout: 20000 }).catch(() => {})
  await page.waitForTimeout(600)
}

export function logEvent(name, data) {
  const line = { t: new Date().toISOString(), name, data }
  fs.appendFileSync(path.join(DATA_DIR, 'events.ndjson'), JSON.stringify(line) + '\n', 'utf8')
  console.log(`[event] ${name} ${JSON.stringify(data)}`)
}
