import { chromium } from 'playwright'
import fs from 'node:fs'
import path from 'node:path'

/**
 * t11 浏览器验收（第一阶段）：真实后端 5190 → vite 代理 → 8000 → 8800。
 *
 * 覆盖：注册 → 建笔记本 → 上传 docx → 提问（阶段 + 逐字 + 来源）→ 上传同一 PDF 两次
 * （去重提示）→ 记录会话 id 与「校验码」，供重启后的第二阶段使用。
 *
 * 产物：docs/shots/35~39-t11-*.png、E:/tmp/t11_data/ui_flow.json
 */
const BASE = process.env.BASE || 'http://localhost:5190'
const DOCX = 'E:/code/final-speedrun/backend/tests/fixtures/os-ch3-scheduling.docx'
const PDF = 'E:/code/final-speedrun/backend/tests/fixtures/os-ch4-deadlock.pdf'
const SHOT_DIR = process.env.SHOT_DIR || 'E:/code/final-speedrun/docs/shots'
const DATA_DIR = 'E:/tmp/t11_data'
fs.mkdirSync(SHOT_DIR, { recursive: true })
fs.mkdirSync(DATA_DIR, { recursive: true })

const QUESTION = '请先在你回答的第一行写「校验码：」加一个你自己编的 4 位数字（例如 校验码：4821），然后回答：进程调度有哪些常见算法？'
const results = { base: BASE, startedAt: new Date().toISOString(), question: QUESTION }
const shot = (name) => path.join(SHOT_DIR, name)

const browser = await chromium.launch()
const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 1.5 })
const page = await ctx.newPage()

const t0 = Date.now()
const elapsed = () => Number(((Date.now() - t0) / 1000).toFixed(2))

const readState = () =>
  page.evaluate(() => {
    const section = document.querySelector('.chat-box')
    const assistants = [...document.querySelectorAll('.msg--assistant')]
    const last = assistants[assistants.length - 1]
    return {
      stage: section?.getAttribute('data-stage') ?? null,
      stageText: document.querySelector('.chat-box__stage')?.textContent?.trim() ?? null,
      waiting: !!document.querySelector('.chat-box__waiting'),
      answer: last?.querySelector('.md-body')?.textContent ?? '',
      sources: document.querySelectorAll('.source').length,
      sourcesSummary: document.querySelector('.sources__summary')?.textContent?.trim() ?? null,
      error: document.querySelector('.chat-box__error')?.textContent?.trim() ?? null,
      messages: document.querySelectorAll('.msg').length,
      conversationId: localStorage.getItem('chat_conversation_id:' + (localStorage.getItem('notebook_active_id') || '')),
    }
  })

async function observeStreaming({ maxMs, shotStage, shotToken }) {
  const start = Date.now()
  const trail = []
  let lastKey = ''
  let stageShot = false
  let tokenShot = false
  let firstTokenAt = null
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
  return { trail, firstTokenAt, final: await readState(), elapsed: Number(((Date.now() - start) / 1000).toFixed(2)) }
}

try {
  // ------------------------------------------------------------ 注册
  await page.goto(BASE, { waitUntil: 'load' })
  await page.waitForSelector('.login__form', { timeout: 20000 })
  const username = 'uit' + Date.now().toString().slice(-9)
  const password = 'verify-pass-123'
  await page.getByRole('tab', { name: '注册' }).click()
  const inputs = page.locator('.login__field input')
  await inputs.nth(0).fill(username)
  await inputs.nth(1).fill(password)
  await page.locator('.login__submit').click()
  await page.waitForSelector('.notebooks-home', { timeout: 30000 })
  results.register = { username, password, emptyState: await page.locator('.notebooks-home__empty').count() }

  // ------------------------------------------------------------ 建笔记本
  await page.locator('.notebooks-home__primary').first().click()
  await page.locator('#new-notebook-title').fill('操作系统复习（t11）')
  await page.locator('.notebooks-home__create-submit').click()
  await page.waitForSelector('.notebook-card', { timeout: 20000 })
  results.createNotebook = {
    cards: await page.locator('.notebook-card').count(),
    title: await page.locator('.notebook-card__title').first().innerText(),
  }
  await page.screenshot({ path: shot('35-t11-home.png') })

  // ------------------------------------------------------------ 进工作区 + 上传 docx
  await page.locator('.notebook-card__open').first().click()
  await page.waitForSelector('.workspace', { timeout: 20000 })
  results.workspace = { title: await page.locator('.workspace__title').innerText() }
  await page.screenshot({ path: shot('36-t11-workspace.png') })

  await page.setInputFiles('input[type=file]', DOCX)
  await page.waitForFunction(
    () => document.querySelector('.file-panel__feedback')?.textContent?.includes('已上传'),
    null,
    { timeout: 180000 },
  )
  await page.waitForSelector('.file-panel__item', { timeout: 20000 })
  results.uploadDocx = {
    feedback: await page.locator('.file-panel__feedback').innerText(),
    files: await page.locator('.file-panel__name').allInnerTexts(),
    meta: await page.locator('.file-panel__meta').allInnerTexts(),
  }
  const notebookId = await page.evaluate(() => localStorage.getItem('notebook_active_id'))
  results.notebookId = notebookId

  // ------------------------------------------------------------ 提问 1（流式）
  await page.locator('.input-bar__textarea').fill(QUESTION)
  await page.locator('.input-bar__send').click()
  const run = await observeStreaming({
    maxMs: 240000,
    shotStage: '37-t11-stream-stage.png',
    shotToken: '38-t11-stream-token.png',
  })
  results.run1 = run
  // 展开来源再读标题（details 折叠时 innerText 为空）
  const sourcesSummary = await page.locator('.sources__summary').first().innerText().catch(() => null)
  await page.locator('.sources__summary').first().click().catch(() => {})
  await page.locator('.source__full summary').first().click().catch(() => {})
  await page.screenshot({ path: shot('39-t11-answer-sources.png'), fullPage: true })
  const sourceTitles = await page.locator('.source__title').allInnerTexts()
  const assistantText = run.final.answer
  const codeMatch = assistantText.match(/校验码[：:]\s*(\d{4})/)
  results.run1.sources = { summary: sourcesSummary, titles: sourceTitles }
  results.run1.assistantHead = assistantText.slice(0, 200)
  results.code = codeMatch ? codeMatch[1] : null
  results.conversationId = await page.evaluate(
    (nid) => localStorage.getItem('chat_conversation_id:' + nid),
    notebookId,
  )
  results.conversationCount = await page.locator('.conversation-list__item').count()

  // ------------------------------------------------------------ 去重提示（同一 PDF 传两次）
  await page.setInputFiles('input[type=file]', PDF)
  await page.waitForFunction(
    () => document.querySelector('.file-panel__feedback')?.textContent?.includes('已上传'),
    null,
    { timeout: 180000 },
  )
  const firstFeedback = await page.locator('.file-panel__feedback').innerText()
  await page.setInputFiles('input[type=file]', PDF)
  await page.waitForFunction(
    () => document.querySelector('.file-panel__feedback')?.textContent?.includes('内容已存在'),
    null,
    { timeout: 60000 },
  )
  const secondFeedback = await page.locator('.file-panel__feedback').innerText()
  await page.screenshot({ path: shot('40-t11-dedup-feedback.png') })
  results.dedupUI = {
    firstFeedback,
    secondFeedback,
    files: await page.locator('.file-panel__name').allInnerTexts(),
  }
} catch (err) {
  results.crash = String(err && err.stack ? err.stack : err)
  await page.screenshot({ path: shot('99-t11-crash.png') }).catch(() => {})
} finally {
  results.finishedAt = new Date().toISOString()
  fs.writeFileSync(path.join(DATA_DIR, 'ui_flow.json'), JSON.stringify(results, null, 2), 'utf-8')
  await browser.close()
}

console.log(
  JSON.stringify(
    {
      register: results.register,
      createNotebook: results.createNotebook,
      workspace: results.workspace,
      uploadDocx: results.uploadDocx,
      notebookId: results.notebookId,
      run1: results.run1 && {
        elapsed: results.run1.elapsed,
        firstTokenAt: results.run1.firstTokenAt,
        stageTrail: results.run1.trail.filter((x) => x.stage),
        sources: results.run1.sources,
        answerChars: results.run1.final.answer.length,
      },
      code: results.code,
      conversationId: results.conversationId,
      conversationCount: results.conversationCount,
      dedupUI: results.dedupUI,
      crash: results.crash,
    },
    null,
    2,
  ),
)
