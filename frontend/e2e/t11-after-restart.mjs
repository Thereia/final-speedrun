import { chromium } from 'playwright'
import fs from 'node:fs'
import path from 'node:path'

/**
 * t11 浏览器验收（第二阶段，后端已重启）：
 * 重新登录 → 打开同一笔记本 → 历史会话列表仍在 → 点开会话，消息从后端回填
 * → 追问「上一轮自己编的校验码」→ 答案里应出现那个只存在于上一轮 assistant 回答里的数字。
 *
 * 产物：docs/shots/41~43-t11-*.png、E:/tmp/t11_data/ui_after_restart.json
 */
const BASE = process.env.BASE || 'http://localhost:5190'
const SHOT_DIR = process.env.SHOT_DIR || 'E:/code/final-speedrun/docs/shots'
const DATA_DIR = 'E:/tmp/t11_data'
const flow = JSON.parse(fs.readFileSync(path.join(DATA_DIR, 'ui_flow.json'), 'utf-8'))
const shot = (name) => path.join(SHOT_DIR, name)

const QUESTION2 = '你上一轮自己编的那个「校验码」是多少？只回答那 4 位数字，不要别的。'
const results = { base: BASE, startedAt: new Date().toISOString(), question2: QUESTION2 }

const browser = await chromium.launch()
// 全新 context：不继承上一阶段的 localStorage，等于用户换浏览器/重启电脑后重新登录
const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 1.5 })
const page = await ctx.newPage()

const t0 = Date.now()
const elapsed = () => Number(((Date.now() - t0) / 1000).toFixed(2))

async function waitForIdle(maxMs) {
  const start = Date.now()
  let firstTokenAt = null
  let answer = ''
  while (Date.now() - start < maxMs) {
    const s = await page.evaluate(() => {
      const assistants = [...document.querySelectorAll('.msg--assistant')]
      const last = assistants[assistants.length - 1]
      return {
        waiting: !!document.querySelector('.chat-box__waiting'),
        stage: document.querySelector('.chat-box')?.getAttribute('data-stage') ?? null,
        answer: last?.querySelector('.md-body')?.textContent ?? '',
        messages: document.querySelectorAll('.msg').length,
      }
    })
    if (firstTokenAt === null && s.answer.length > 0) {
      firstTokenAt = Number(((Date.now() - start) / 1000).toFixed(2))
    }
    answer = s.answer
    if (!s.waiting && s.answer.length > 0) break
    await page.waitForTimeout(150)
  }
  return { firstTokenAt, answer, elapsed: Number(((Date.now() - start) / 1000).toFixed(2)) }
}

try {
  // ------------------------------------------------------------ 重新登录
  await page.goto(BASE, { waitUntil: 'load' })
  await page.waitForSelector('.login__form', { timeout: 20000 })
  const inputs = page.locator('.login__field input')
  await inputs.nth(0).fill(flow.register.username)
  await inputs.nth(1).fill(flow.register.password)
  await page.locator('.login__submit').click()
  await page.waitForSelector('.notebooks-home', { timeout: 30000 })
  await page.waitForSelector('.notebook-card', { timeout: 20000 })
  results.login = {
    homeVisible: true,
    cards: await page.locator('.notebook-card__title').allInnerTexts(),
    sourceCounts: await page.locator('.notebook-card__sources').allInnerTexts(),
  }
  await page.screenshot({ path: shot('41-t11-after-restart-home.png') })

  // ------------------------------------------------------------ 进笔记本看历史
  await page.locator('.notebook-card__open').first().click()
  await page.waitForSelector('.workspace', { timeout: 20000 })
  await page.waitForFunction(
    () => document.querySelectorAll('.conversation-list__item').length > 0,
    null,
    { timeout: 30000 },
  )
  results.workspace = {
    title: await page.locator('.workspace__title').innerText(),
    files: await page.locator('.file-panel__name').allInnerTexts(),
    conversations: await page.locator('.conversation-list__item').allInnerTexts(),
  }
  await page.screenshot({ path: shot('42-t11-after-restart-history.png') })

  // 点开会话：消息应从后端回填
  await page.locator('.conversation-list__item').first().click()
  await page.waitForSelector('.msg--assistant', { timeout: 30000 })
  await page.waitForFunction(
    (n) => document.querySelectorAll('.msg').length >= n,
    2,
    { timeout: 30000 },
  )
  const restored = await page.evaluate(() => ({
    messages: document.querySelectorAll('.msg').length,
    userText: document.querySelector('.msg--user .msg__text')?.textContent ?? '',
    assistantText: document.querySelector('.msg--assistant .md-body')?.textContent ?? '',
    sources: document.querySelectorAll('.source').length,
    conversationId: localStorage.getItem(
      'chat_conversation_id:' + (localStorage.getItem('notebook_active_id') || ''),
    ),
  }))
  results.restored = {
    ...restored,
    assistantHead: restored.assistantText.slice(0, 160),
    containsCode: flow.code ? restored.assistantText.includes(flow.code) : false,
    sameConversation: restored.conversationId === flow.conversationId,
  }

  // 后端历史接口原始响应（与 UI 对照）
  results.historyApi = await page.evaluate(async (notebookId) => {
    const token = localStorage.getItem('access_token')
    const headers = { Authorization: `Bearer ${token}` }
    const convs = await (await fetch(`/api/notebooks/${notebookId}/conversations`, { headers })).json()
    const cid = convs.conversations?.[0]?.conversation_id
    const msgs = cid
      ? await (await fetch(`/api/notebooks/${notebookId}/conversations/${cid}/messages`, { headers })).json()
      : null
    return { convs, msgs }
  }, flow.notebookId)

  // ------------------------------------------------------------ 追问：模型能否看到上一轮自己的回答
  await page.locator('.input-bar__textarea').fill(QUESTION2)
  await page.locator('.input-bar__send').click()
  const run2 = await waitForIdle(240000)
  results.followup = {
    ...run2,
    answerHead: run2.answer.slice(0, 200),
    containsCode: flow.code ? run2.answer.includes(flow.code) : false,
    messages: await page.locator('.msg').count(),
    conversations: await page.locator('.conversation-list__item').count(),
    conversationId: await page.evaluate(
      (nid) => localStorage.getItem('chat_conversation_id:' + nid),
      flow.notebookId,
    ),
  }
  await page.screenshot({ path: shot('43-t11-after-restart-followup.png'), fullPage: true })
} catch (err) {
  results.crash = String(err && err.stack ? err.stack : err)
  await page.screenshot({ path: shot('99-t11-restart-crash.png') }).catch(() => {})
} finally {
  results.finishedAt = new Date().toISOString()
  fs.writeFileSync(path.join(DATA_DIR, 'ui_after_restart.json'), JSON.stringify(results, null, 2), 'utf-8')
  await browser.close()
}

console.log(JSON.stringify(results, null, 2))
