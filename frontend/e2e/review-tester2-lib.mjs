/**
 * review-tester2 公共工具：只施加输入、观察结果。
 *
 * 三条铁律落在代码里：
 * 1) 每个异常观察前先打 GET /api/health；
 * 2) HTTP status 0 / fetch failed 先归类为「环境不可用」并留痕，不计入产品问题；
 * 3) 只记录实际跑出来的结果，不推测。
 */
import { chromium } from 'playwright'
import fs from 'node:fs'
import path from 'node:path'

export const BASE = process.env.BASE || 'http://localhost:5173'
export const API = process.env.API || 'http://localhost:8000/api'
export const SHOT_DIR = 'E:/code/final-speedrun/frontend/shots/review-tester2'
export const DATA_DIR = path.join(SHOT_DIR, '_data')
export const STATE_FILE = path.join(DATA_DIR, 'state.json')
fs.mkdirSync(SHOT_DIR, { recursive: true })
fs.mkdirSync(DATA_DIR, { recursive: true })

export function shotPath(name) {
  return path.join(SHOT_DIR, name.endsWith('.png') ? name : `${name}.png`)
}

/** kind: confirmed（确认问题）/ ok（验证通过）/ unconfirmed（未能复现）/ env（环境不可用） */
export function record(kind, id, data) {
  const entry = { kind, id, at: new Date().toISOString(), ...data }
  const file = path.join(DATA_DIR, 'results.jsonl')
  fs.appendFileSync(file, `${JSON.stringify(entry)}\n`, 'utf8')
  const tag = {
    confirmed: 'PROBLEM',
    ok: 'ok     ',
    unconfirmed: 'n/a    ',
    env: 'ENV    ',
  }[kind] || 'log    '
  console.log(`[${tag}] ${id}: ${data.title ?? ''}`)
  if (data.actual) console.log(`         实际: ${String(data.actual).slice(0, 500)}`)
  return entry
}

export function saveJson(name, obj) {
  const p = path.join(DATA_DIR, name)
  fs.writeFileSync(p, JSON.stringify(obj, null, 2), 'utf8')
  return p
}

export function loadJson(name) {
  return JSON.parse(fs.readFileSync(path.join(DATA_DIR, name), 'utf8'))
}

export async function shot(page, name, { fullPage = false } = {}) {
  const p = shotPath(name)
  await page.screenshot({ path: p, fullPage })
  return path.basename(p)
}

/* ------------------------------------------------------------------ health */

export async function health() {
  const t0 = Date.now()
  try {
    const res = await fetch(`${API}/health`, { signal: AbortSignal.timeout(8000) })
    const text = await res.text()
    return { status: res.status, text: text.slice(0, 200), ms: Date.now() - t0 }
  } catch (e) {
    return { status: 0, error: String(e).slice(0, 200), ms: Date.now() - t0 }
  }
}

/**
 * 出现异常结果前必须调用。返回 health 是否 200。
 * 非 200 时写一条 env 记录，调用方据此把观察标成「环境不可用，未验证」。
 */
export async function guardHealth(contextId, detail = '') {
  const h = await health()
  if (h.status !== 200) {
    record('env', `${contextId}-health`, {
      title: `环境不可用：${contextId} 异常前 GET /api/health 非 200`,
      actual: `HTTP ${h.status} ${h.text ?? h.error ?? ''}`,
      evidence: { health: h, detail: String(detail).slice(0, 500) },
      severity: 'N/A',
    })
  }
  return h
}

/* ---------------------------------------------------------------- HTTP 客户端 */

let callSeq = 0
export async function call(method, urlPath, opts = {}) {
  const {
    token,
    body,
    form,
    rawBody,
    headers = {},
    timeoutMs = 180000,
  } = opts
  const h = { ...headers }
  if (token) h.Authorization = `Bearer ${token}`
  let payload
  if (form) {
    payload = form
  } else if (rawBody !== undefined) {
    payload = rawBody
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
      signal: AbortSignal.timeout(timeoutMs),
    })
    const text = await res.text()
    let json = null
    try {
      json = JSON.parse(text)
    } catch {
      /* 非 JSON */
    }
    callSeq += 1
    return {
      seq: callSeq,
      status: res.status,
      headers: Object.fromEntries(res.headers),
      text,
      json,
      ms: Date.now() - t0,
    }
  } catch (e) {
    callSeq += 1
    return { seq: callSeq, status: 0, error: String(e).slice(0, 300), ms: Date.now() - t0 }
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

/* --------------------------------------------------------------------- 账号 */

export function stamp() {
  return new Date().toISOString().replace(/[-:TZ.]/g, '').slice(0, 14)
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

export async function createNotebook(token, title) {
  return call('POST', '/notebooks', { token, body: { title } })
}

export async function uploadFile(token, notebookId, filename, content, mime) {
  const form = new FormData()
  const blob = new Blob([content], { type: mime || 'application/octet-stream' })
  form.append('file', blob, filename)
  return call('POST', `/notebooks/${encodeURIComponent(notebookId)}/files`, { token, form })
}

export async function getNotebook(token, notebookId) {
  return call('GET', `/notebooks/${encodeURIComponent(notebookId)}`, { token })
}

export function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms))
}

/* ------------------------------------------------------------------ SSE 读取 */

/**
 * 打开流式对话并收集帧。
 *
 * abortOnSources=true 时，收到 sources 帧就立刻断开——用于验证「检索范围」，
 * 不用等 30~60 秒的真实生成。sources 帧由 retrieve 节点一次性发出。
 */
export async function readStream(token, notebookId, body, opts = {}) {
  const {
    maxMs = 30000,
    abortOnSources = false,
    signal: externalSignal,
    onFrame,
  } = opts
  const frames = []
  const t0 = Date.now()
  const ac = new AbortController()
  const onExternalAbort = () => ac.abort()
  if (externalSignal) externalSignal.addEventListener('abort', onExternalAbort, { once: true })
  let firstByteMs = null
  let firstTokenMs = null
  let status = 0
  let errorText = null
  let aborted = false
  let openError = null
  const timer = setTimeout(() => {
    aborted = true
    ac.abort()
  }, maxMs)
  try {
    const res = await fetch(`${API}/notebooks/${encodeURIComponent(notebookId)}/chat/stream`, {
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
      errorText = (await res.text()).slice(0, 500)
      return { status, frames, frameNames: {}, firstByteMs, firstTokenMs, errorText, ms: Date.now() - t0, aborted: false, openError }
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
        frames.push(ev)
        if (ev.data?.type === 'token' && firstTokenMs === null) firstTokenMs = Date.now() - t0
        if (onFrame) onFrame(ev)
        if (abortOnSources && ev.data?.type === 'sources') {
          aborted = true
          ac.abort()
          throw new DOMException('aborted-on-sources', 'AbortError')
        }
      }
    }
  } catch (e) {
    if (e?.name !== 'AbortError') openError = String(e).slice(0, 300)
  } finally {
    clearTimeout(timer)
    if (externalSignal) externalSignal.removeEventListener('abort', onExternalAbort)
  }
  return {
    status,
    frames,
    frameNames: summarizeFrames(frames),
    sources: frames.find((f) => f.data?.type === 'sources')?.data?.sources ?? null,
    done: frames.find((f) => f.data?.type === 'done')?.data ?? null,
    errorFrame: frames.find((f) => f.data?.type === 'error')?.data ?? null,
    firstByteMs,
    firstTokenMs,
    errorText,
    openError,
    ms: Date.now() - t0,
    aborted,
  }
}

function parseSseChunk(chunk) {
  const lines = chunk.split('\n')
  const dataLines = []
  for (const line of lines) {
    if (line.startsWith('data:')) dataLines.push(line.slice(5).replace(/^ /, ''))
  }
  if (dataLines.length === 0) return null
  const raw = dataLines.join('\n').trim()
  if (!raw) return null
  let data = raw
  try {
    data = JSON.parse(raw)
  } catch {
    /* keep raw */
  }
  return { raw, data }
}

function summarizeFrames(frames) {
  const counts = {}
  for (const f of frames) {
    const k = f.data?.type ?? 'unknown'
    counts[k] = (counts[k] ?? 0) + 1
  }
  return counts
}

/* ------------------------------------------------------------------ 浏览器侧 */

export async function launch({ viewport, storageState } = {}) {
  const browser = await chromium.launch()
  const ctx = await browser.newContext({
    viewport: viewport || { width: 1440, height: 900 },
    deviceScaleFactor: 1,
    locale: 'zh-CN',
    timezoneId: 'Asia/Shanghai',
    ...(storageState ? { storageState } : {}),
  })
  const page = await ctx.newPage()
  const log = { console: [], pageerror: [], net: [], dialogs: [], requests: [] }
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
  page.on('request', (r) => {
    if (r.url().includes('/api/')) {
      log.requests.push(`${r.method()} ${new URL(r.url()).pathname}`)
    }
  })
  page.on('dialog', async (d) => {
    log.dialogs.push(`${d.type()}: ${d.message().slice(0, 300)}`)
    try {
      await d.dismiss()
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
  await page.locator('button.notebooks-home__primary').first().waitFor({ timeout: 20000 })
}

export async function uiRegister(page, username, password) {
  await page.goto(BASE, { waitUntil: 'domcontentloaded' })
  await page.getByRole('tab', { name: '注册' }).click()
  await page.getByLabel('用户名').fill(username)
  await page.getByLabel('密码').fill(password)
  await page.getByRole('button', { name: '注册并登录' }).click()
  await page.locator('button.notebooks-home__primary').first().waitFor({ timeout: 20000 })
}

export async function setTokens(page, accessToken, refreshToken, username) {
  await page.evaluate(
    ({ a, r, u }) => {
      localStorage.setItem('access_token', a)
      localStorage.setItem('refresh_token', r)
      localStorage.setItem('username', u)
    },
    { a: accessToken, r: refreshToken, u: username },
  )
}

export function nowLocal() {
  const d = new Date()
  const pad = (n) => String(n).padStart(2, '0')
  return {
    iso: d.toISOString(),
    hhmm: `${pad(d.getHours())}:${pad(d.getMinutes())}`,
    mdhhmm: `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`,
    h: d.getHours(),
    m: d.getMinutes(),
  }
}
