import { chromium } from 'playwright'
import fs from 'node:fs'
import path from 'node:path'

/**
 * 破坏性测试公共工具。
 *
 * 只做「施加输入 + 观察结果」，不改任何被测代码、不碰数据库。
 * 所有结果写到 _data/results.jsonl，最后据此写报告（避免凭记忆编结论）。
 */
export const BASE = process.env.BASE || 'http://localhost:5173'
export const API = process.env.API || 'http://localhost:8000/api'
export const SHOT_DIR = 'E:/code/final-speedrun/frontend/shots/review-adversarial'
export const DATA_DIR = path.join(SHOT_DIR, '_data')
export const RESULT_FILE = path.join(DATA_DIR, 'results.jsonl')
fs.mkdirSync(SHOT_DIR, { recursive: true })
fs.mkdirSync(DATA_DIR, { recursive: true })

export function shotPath(name) {
  return path.join(SHOT_DIR, name.endsWith('.png') ? name : `${name}.png`)
}

/** 记录一条观察。kind: confirmed（确认问题）/ ok（顶住了）/ unconfirmed（没复现） */
export function record(kind, id, data) {
  const entry = { kind, id, at: new Date().toISOString(), ...data }
  fs.appendFileSync(RESULT_FILE, `${JSON.stringify(entry)}\n`, 'utf8')
  const tag = kind === 'confirmed' ? 'PROBLEM' : kind === 'ok' ? 'ok     ' : 'n/a    '
  console.log(`[${tag}] ${id}: ${data.title ?? ''}`)
  return entry
}

export function saveJson(name, obj) {
  const p = path.join(DATA_DIR, name)
  fs.writeFileSync(p, JSON.stringify(obj, null, 2), 'utf8')
  return p
}

export async function shot(page, name, { fullPage = false } = {}) {
  const p = shotPath(name)
  await page.screenshot({ path: p, fullPage })
  return path.basename(p)
}

/** ---------------------------------------------------------------- HTTP 客户端 */

export async function call(method, urlPath, opts = {}) {
  const {
    token,
    body,
    form,
    headers = {},
    timeoutMs = 180000,
    redirect = 'follow',
  } = opts
  const h = { ...headers }
  if (token) h.Authorization = `Bearer ${token}`
  let payload
  if (form) {
    payload = form
  } else if (body !== undefined) {
    h['Content-Type'] = 'application/json'
    payload = JSON.stringify(body)
  }
  const t0 = Date.now()
  try {
    const res = await fetch(`${API}${urlPath}`, {
      method,
      headers: h,
      body: payload,
      redirect,
      signal: AbortSignal.timeout(timeoutMs),
    })
    const text = await res.text()
    let json = null
    try {
      json = JSON.parse(text)
    } catch {
      /* 非 JSON */
    }
    return {
      status: res.status,
      headers: Object.fromEntries(res.headers),
      text,
      json,
      ms: Date.now() - t0,
    }
  } catch (e) {
    return { status: 0, error: String(e).slice(0, 300), ms: Date.now() - t0 }
  }
}

export function snippet(res, n = 300) {
  if (!res) return ''
  const t = res.text ?? JSON.stringify(res.json ?? res.error ?? '')
  return String(t).slice(0, n)
}

export function describe(res) {
  if (!res) return 'no response'
  return `${res.ms}ms HTTP ${res.status} ${snippet(res, 220)}`
}

export async function register(username, password) {
  const res = await call('POST', '/auth/register', { body: { username, password } })
  if (res.status !== 201) throw new Error(`register failed: ${describe(res)}`)
  return { username, ...res.json }
}

export async function login(username, password) {
  const res = await call('POST', '/auth/login', { body: { username, password } })
  if (res.status !== 200) throw new Error(`login failed: ${describe(res)}`)
  return { username, ...res.json }
}

export async function refresh(tok) {
  return call('POST', '/auth/refresh', { body: { refresh_token: tok } })
}

export async function createNotebook(token, title) {
  const res = await call('POST', '/notebooks', { token, body: { title } })
  return res
}

/** 上传文件到笔记本：content 可以是 Buffer，filename 决定扩展名/路径穿越载荷 */
export async function uploadFile(token, notebookId, filename, content, mime) {
  const form = new FormData()
  const blob = new Blob([content], { type: mime || 'application/octet-stream' })
  form.append('file', blob, filename)
  return call('POST', `/notebooks/${notebookId}/files`, { token, form })
}

/** 打 SSE：只读前 N 秒的帧，然后主动断开（模拟用户中途离开，同时避免苦等 60s） */
export async function readStream(token, notebookId, body, { maxMs = 25000, onFrame } = {}) {
  const frames = []
  const t0 = Date.now()
  const ac = new AbortController()
  let firstByteMs = null
  let firstTokenMs = null
  let status = 0
  let errorText = null
  const timer = setTimeout(() => ac.abort(), maxMs)
  try {
    const res = await fetch(`${API}/notebooks/${notebookId}/chat/stream`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'text/event-stream',
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      body: JSON.stringify(body),
      signal: ac.signal,
    })
    status = res.status
    if (!res.body || !res.ok) {
      errorText = (await res.text()).slice(0, 400)
      return { status, frames, firstByteMs, firstTokenMs, errorText, ms: Date.now() - t0, aborted: false }
    }
    const reader = res.body.getReader()
    const decoder = new TextDecoder()
    let buf = ''
    while (true) {
      const { value, done } = await reader.read()
      if (done) break
      if (firstByteMs === null) firstByteMs = Date.now() - t0
      buf += decoder.decode(value, { stream: true })
      let idx
      while ((idx = buf.indexOf('\n\n')) >= 0) {
        const chunk = buf.slice(0, idx)
        buf = buf.slice(idx + 2)
        const ev = parseSseChunk(chunk)
        if (!ev) continue
        // 本项目的帧类型在 JSON 的 type 字段里（不是 SSE 的 event: 行）
        ev.event = ev.data?.type ?? ev.event
        frames.push(ev)
        if (ev.event === 'token' && firstTokenMs === null) firstTokenMs = Date.now() - t0
        if (onFrame) onFrame(ev)
      }
    }
  } catch (e) {
    if (onFrame) onFrame({ event: '__aborted_or_error', data: String(e).slice(0, 200) })
  } finally {
    clearTimeout(timer)
  }
  return {
    status,
    frames,
    frameNames: summarizeFrames(frames),
    firstByteMs,
    firstTokenMs,
    errorText,
    ms: Date.now() - t0,
    aborted: Date.now() - t0 >= maxMs,
  }
}

function parseSseChunk(chunk) {
  const lines = chunk.split('\n')
  let event = 'message'
  const dataLines = []
  for (const line of lines) {
    if (line.startsWith('event:')) event = line.slice(6).trim()
    else if (line.startsWith('data:')) dataLines.push(line.slice(5).trim())
  }
  if (dataLines.length === 0 && event === 'message') return null
  const raw = dataLines.join('\n')
  let data = raw
  try {
    data = JSON.parse(raw)
  } catch {
    /* keep raw */
  }
  return { event, data }
}

function summarizeFrames(frames) {
  const counts = {}
  for (const f of frames) counts[f.event] = (counts[f.event] ?? 0) + 1
  return counts
}

/** ------------------------------------------------------------------ 浏览器侧 */

export async function launch({ storageState, viewport, offlineFirst = false } = {}) {
  const browser = await chromium.launch()
  const ctx = await browser.newContext({
    viewport: viewport || { width: 1440, height: 900 },
    deviceScaleFactor: 1,
    locale: 'zh-CN',
    ...(storageState ? { storageState } : {}),
  })
  if (offlineFirst) await ctx.setOffline(true)
  const page = await ctx.newPage()
  const log = { console: [], pageerror: [], net: [], dialogs: [], alerts: [] }
  page.on('console', (m) => {
    if (m.type() === 'error' || m.type() === 'warning') {
      log.console.push(`${m.type()}: ${m.text().slice(0, 300)}`)
    }
  })
  page.on('pageerror', (e) => log.pageerror.push(String(e).slice(0, 300)))
  page.on('requestfailed', (r) => {
    if (!/chrome-extension|favicon/.test(r.url())) {
      log.net.push(`FAILED ${r.method()} ${r.url().slice(0, 160)} ${r.failure()?.errorText}`)
    }
  })
  page.on('response', (r) => {
    if (r.url().includes('/api/') && r.status() >= 400) {
      log.net.push(`${r.status()} ${r.request().method()} ${r.url().slice(0, 200)}`)
    }
  })
  page.on('dialog', async (d) => {
    log.dialogs.push(`${d.type()}: ${d.message().slice(0, 200)}`)
    // 默认接受，避免 confirm 阻塞；个别测试可覆盖
    try {
      await d.accept()
    } catch {
      /* ignore */
    }
  })
  return { browser, ctx, page, log }
}

export async function uiLogin(page, username, password) {
  await page.goto(BASE, { waitUntil: 'domcontentloaded' })
  await page.getByLabel('用户名').fill(username)
  await page.getByLabel('密码').fill(password)
  await page.getByRole('button', { name: '登录' }).click()
  await page.getByRole('button', { name: '新建笔记本' }).waitFor({ timeout: 15000 })
}

export async function uiCreateNotebook(page, title) {
  await page.getByRole('button', { name: '新建笔记本' }).click()
  const input = page.locator('#new-notebook-title')
  await input.fill(title)
  await page.locator('.notebooks-home__create').getByRole('button', { name: /创建|新建/ }).first().click()
  await page.waitForTimeout(800)
}

export async function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms))
}

export function timer() {
  const t0 = Date.now()
  return { elapsed: () => Number(((Date.now() - t0) / 1000).toFixed(2)), ms: () => Date.now() - t0 }
}
