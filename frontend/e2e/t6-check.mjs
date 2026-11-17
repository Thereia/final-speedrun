import { chromium } from 'playwright'
import fs from 'node:fs'
import path from 'node:path'

/**
 * t6 浏览器端验收：对真实后端（vite dev :5180 → /api 代理 → 后端 :8400）+ 真实 LLM。
 *
 * 覆盖：
 *   注册 → 自动登录 → 上传 docx → 勾选文档 → 提问（阶段帧/token 逐字/来源/收尾）
 *   → 追问续接同一会话 → 删除文档 → 登出回登录页
 *
 * 产物：docs/shots/24~29 截图 + E:/tmp/t6_data/ui_verify.json
 */

const BASE = process.env.BASE || 'http://localhost:5180'
const FIXTURE = 'E:/code/final-speedrun/backend/tests/fixtures/os-ch3-scheduling.docx'
const SHOT_DIR = process.env.SHOT_DIR || 'E:/code/final-speedrun/docs/shots'
fs.mkdirSync(SHOT_DIR, { recursive: true })
const DATA_DIR = 'E:/tmp/t6_data'
fs.mkdirSync(DATA_DIR, { recursive: true })

const results = { base: BASE, startedAt: new Date().toISOString(), timeline: [] }
const shot = (name) => path.join(SHOT_DIR, name)

const browser = await chromium.launch()
const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 1.5 })
const page = await ctx.newPage()

const t0 = Date.now()
const now = () => Number(((Date.now() - t0) / 1000).toFixed(2))

const readState = () =>
  page.evaluate(() => {
    const section = document.querySelector('.chat-box')
    const assistants = [...document.querySelectorAll('.msg--assistant')]
    const last = assistants[assistants.length - 1]
    return {
      stage: section?.getAttribute('data-stage') ?? null,
      stageText: document.querySelector('.chat-box__stage')?.textContent?.trim() ?? null,
      waiting: !!document.querySelector('.chat-box__waiting'),
      waitingHint: document.querySelector('.chat-box__waiting-hint')?.textContent?.trim() ?? null,
      answer: last?.querySelector('.md-body')?.textContent ?? '',
      caret: !!document.querySelector('.msg__caret'),
      sources: document.querySelectorAll('.source').length,
      sourcesSummary: document.querySelector('.sources__summary')?.textContent?.trim() ?? null,
      interrupted: !!document.querySelector('.chat-box__interrupted'),
      error: document.querySelector('.chat-box__error')?.textContent?.trim() ?? null,
      messages: document.querySelectorAll('.msg').length,
      session: localStorage.getItem('chat_session_id'),
    }
  })

/** 轮询整段等待期：记录阶段切换与字数增长，直到 waiting 消失 */
async function observeStreaming({ label, maxMs, shotStage, shotToken }) {
  const start = Date.now()
  const trail = []
  let lastKey = ''
  let stageShot = false
  let tokenShot = false
  let firstTokenAt = null
  let stageAt = null
  while (Date.now() - start < maxMs) {
    const s = await readState()
    const key = `${s.stage}|${s.waiting}|${s.answer.length}`
    if (key !== lastKey) {
      trail.push({
        t: Number(((Date.now() - start) / 1000).toFixed(2)),
        stage: s.stage,
        stageText: s.stageText,
        waiting: s.waiting,
        answerChars: s.answer.length,
        sources: s.sources,
      })
      lastKey = key
    }
    if (s.stage && stageAt === null) {
      stageAt = Number(((Date.now() - start) / 1000).toFixed(2))
    }
    if (!stageShot && s.stage) {
      await page.screenshot({ path: shot(shotStage) })
      stageShot = true
    }
    if (!tokenShot && s.answer.length > 0) {
      firstTokenAt = Number(((Date.now() - start) / 1000).toFixed(2))
      await page.screenshot({ path: shot(shotToken) })
      tokenShot = true
    }
    if (!s.waiting && (stageShot || tokenShot)) break
    await page.waitForTimeout(120)
  }
  // 收尾态
  const final = await readState()
  return {
    label,
    trail,
    stageAppearedAt: stageAt,
    firstTokenAt,
    final,
    elapsed: Number(((Date.now() - start) / 1000).toFixed(2)),
    finished: !final.waiting,
  }
}

try {
  // ------------------------------------------------------------ 打开应用
  await page.goto(BASE, { waitUntil: 'load' })
  await page.waitForSelector('.login__form', { timeout: 20000 })
  results.initialPage = { loginVisible: true, title: await page.title() }

  // ------------------------------------------------------------ 注册
  const username = 'uivf' + Date.now().toString().slice(-9)
  const password = 'verify-pass-123'
  await page.getByRole('tab', { name: '注册' }).click()
  const inputs = page.locator('.login__field input')
  await inputs.nth(0).fill(username)
  await inputs.nth(1).fill(password)
  await page.screenshot({ path: shot('24-t6-register.png') })
  await page.locator('.login__submit').click()
  await page.waitForSelector('.home__header', { timeout: 30000 })
  results.register = {
    username,
    homeVisible: true,
    tokenStored: await page.evaluate(() => !!localStorage.getItem('access_token')),
  }

  // ------------------------------------------------------------ 上传 docx
  const panelCountBefore = await page.locator('.doc-list__item').count()
  await page.setInputFiles('input[type=file]', FIXTURE)
  await page.waitForFunction(
    () => document.querySelector('.upload-zone__feedback')?.textContent?.includes('已上传'),
    null,
    { timeout: 180000 },
  )
  const feedback = await page.locator('.upload-zone__feedback').innerText()
  await page.waitForFunction(
    (n) => document.querySelectorAll('.doc-list__item').length > n,
    panelCountBefore,
    { timeout: 20000 },
  )
  const titles = await page.locator('.doc-row__title').allInnerTexts()
  const chunkMeta = await page.locator('.doc-row__chunks').allInnerTexts()
  await page.screenshot({ path: shot('25-t6-uploaded.png') })
  results.upload = { feedback, panelCountBefore, titles, chunkMeta }

  // 勾选刚上传的文档（列表里最新一篇）
  await page.locator('.doc-row__main input[type=checkbox]').first().click()
  results.selected = await page.evaluate(
    () => document.querySelectorAll('.doc-row__main input[type=checkbox]:checked').length,
  )

  // ------------------------------------------------------------ 提问 1
  const QUESTION_1 = '第 3 章进程调度讲了哪些调度算法？请对比 FCFS、SJF 和时间片轮转。'
  await page.locator('.input-bar__textarea').fill(QUESTION_1)
  const askAt = now()
  await page.locator('.input-bar__send').click()
  const run1 = await observeStreaming({
    label: 'q1',
    maxMs: 240000,
    shotStage: '26-t6-stage-waiting.png',
    shotToken: '27-t6-token-streaming.png',
  })
  run1.askAt = askAt
  results.run1 = run1

  await page.screenshot({ path: shot('28-t6-answer.png'), fullPage: true })
  const chips = await page.locator('.msg__chips .chip').allInnerTexts()
  const sourcesSummary = await page
    .locator('.sources__summary')
    .innerText()
    .catch(() => null)
  const sourceTitles = await page.locator('.source__title').allInnerTexts()
  await page.locator('.sources__summary').first().click().catch(() => {})
  await page.locator('.source__full summary').first().click().catch(() => {})
  await page.screenshot({ path: shot('29-t6-sources.png'), fullPage: true })
  results.run1.sourcesUI = {
    summary: sourcesSummary,
    titles: sourceTitles,
    expandedFullVisible: await page.locator('.source__content').first().isVisible().catch(() => false),
  }
  results.run1.chips = chips
  results.sessionAfterRun1 = await page.evaluate(() => localStorage.getItem('chat_session_id'))

  // ------------------------------------------------------------ 追问（同一会话）
  const QUESTION_2 = '沿着上面的内容，再举一个时间片轮转计算平均周转时间的例子。'
  await page.locator('.input-bar__textarea').fill(QUESTION_2)
  const askAt2 = now()
  await page.locator('.input-bar__send').click()
  const run2 = await observeStreaming({
    label: 'q2-followup',
    maxMs: 240000,
    shotStage: '30-t6-followup-stage.png',
    shotToken: '31-t6-followup-token.png',
  })
  run2.askAt = askAt2
  results.run2 = run2
  results.followup = {
    sessionBefore: results.sessionAfterRun1,
    sessionAfter: await page.evaluate(() => localStorage.getItem('chat_session_id')),
    messageCount: await page.locator('.msg').count(),
    sameSession:
      results.sessionAfterRun1 !== null &&
      results.sessionAfterRun1 === (await page.evaluate(() => localStorage.getItem('chat_session_id'))),
  }
  await page.screenshot({ path: shot('32-t6-followup-answer.png'), fullPage: true })

  // ------------------------------------------------------------ 删除文档
  const docItemsBefore = await page.locator('.doc-list__item').count()
  const dialogMessages = []
  page.on('dialog', async (dialog) => {
    dialogMessages.push(dialog.message())
    await dialog.accept()
  })
  await page.locator('.doc-row__delete').first().click()
  await page.waitForFunction(
    (n) => document.querySelectorAll('.doc-list__item').length === n - 1,
    docItemsBefore,
    { timeout: 30000 },
  )
  const docItemsAfter = await page.locator('.doc-list__item').count()
  await page.screenshot({ path: shot('33-t6-after-delete.png') })
  results.delete = { docItemsBefore, docItemsAfter, dialogMessages }

  // 删除后直接调检索接口，证明向量不再命中
  results.searchAfterDelete = await page.evaluate(async () => {
    const token = localStorage.getItem('access_token')
    const res = await fetch('/api/documents/search?query=' + encodeURIComponent('进程调度'), {
      headers: { Authorization: `Bearer ${token}` },
    })
    return { status: res.status, body: await res.json() }
  })

  // ------------------------------------------------------------ 登出
  await page.locator('.home__logout').click()
  await page.waitForSelector('.login__form', { timeout: 15000 })
  await page.screenshot({ path: shot('34-t6-logout.png') })
  results.logout = {
    loginVisible: (await page.locator('.login__form').count()) === 1,
    token: await page.evaluate(() => localStorage.getItem('access_token')),
    session: await page.evaluate(() => localStorage.getItem('chat_session_id')),
  }
  await page.reload({ waitUntil: 'load' })
  await page.waitForSelector('.login__form', { timeout: 15000 })
  results.logout.afterReloadStillLogin = (await page.locator('.login__form').count()) === 1
} catch (err) {
  results.crash = String(err && err.stack ? err.stack : err)
  await page.screenshot({ path: shot('99-t6-crash.png') }).catch(() => {})
} finally {
  results.finishedAt = new Date().toISOString()
  fs.writeFileSync(path.join(DATA_DIR, 'ui_verify.json'), JSON.stringify(results, null, 2), 'utf-8')
  await browser.close()
}

// 控制台摘要
const summary = {
  register: results.register,
  upload: results.upload,
  selected: results.selected,
  run1: results.run1 && {
    stageAppearedAt: results.run1.stageAppearedAt,
    firstTokenAt: results.run1.firstTokenAt,
    elapsed: results.run1.elapsed,
    finished: results.run1.finished,
    stageTrail: results.run1.trail.filter((x) => x.stage).slice(0, 20),
    sourcesUI: results.run1.sourcesUI,
    chips: results.run1.chips,
  },
  sessionAfterRun1: results.sessionAfterRun1,
  run2: results.run2 && {
    stageAppearedAt: results.run2.stageAppearedAt,
    firstTokenAt: results.run2.firstTokenAt,
    elapsed: results.run2.elapsed,
    finished: results.run2.finished,
  },
  followup: results.followup,
  delete: results.delete,
  searchAfterDelete: results.searchAfterDelete,
  logout: results.logout,
  crash: results.crash,
}
console.log(JSON.stringify(summary, null, 2))
