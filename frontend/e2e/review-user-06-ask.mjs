import { launch, shot, saveJson, STATE, report } from './review-user-lib.mjs'

/**
 * 阶段 6：第一次提问。
 * 问题刻意只从上传的 docx 里能得到答案（实验三评分构成、迟交扣分、实验环境）。
 * 记录：点发送后多久出现任何回应 → 多久出现第一段正文 → 多久彻底结束（发送按钮恢复）。
 * 同时按 5 / 10 / 15 / 30 / 45 / 60 / 90 / 120 秒截图，留「等太久」的证据。
 */
const BASE = 'http://localhost:5173/'
const QUESTION = '实验三的评分是怎么构成的？迟交怎么扣分？'
const { browser, ctx, page, log } = await launch({ storageState: STATE })
const notes = { question: QUESTION, timeline: [], shots: [] }

await page.goto(BASE, { waitUntil: 'domcontentloaded' })
await page.waitForTimeout(1800)
// 上次停在笔记本里的话，刷新后可能直接回到笔记本（记录这一点）
notes.landedDirectlyInWorkspace = (await page.locator('.input-bar textarea, textarea').count()) > 0
if (!notes.landedDirectlyInWorkspace) {
  await page.getByText('数据库事务复习').first().click()
  await page.waitForTimeout(1500)
}
report(`刷新后是否直接回到笔记本内部：${notes.landedDirectlyInWorkspace}`)

const area = () => page.evaluate(() => {
  const main = document.querySelector('.chat-box') || document.querySelector('.workspace__main') || document.body
  const assistants = [...document.querySelectorAll('.msg--assistant')]
  const last = assistants[assistants.length - 1]
  return {
    body: main.innerText.replace(/\n{2,}/g, '\n').slice(0, 2500),
    msgCount: document.querySelectorAll('.msg').length,
    assistantCount: assistants.length,
    lastAssistantLen: last ? last.innerText.length : 0,
    stage: document.querySelector('.chat-box__stage')?.innerText?.trim() ?? null,
    waiting: !!document.querySelector('.chat-box__waiting'),
    sendDisabled: document.querySelector('.input-bar__send')?.disabled ?? null,
    sendText: document.querySelector('.input-bar__send')?.innerText?.trim() ?? null,
  }
})

const input = page.locator('.input-bar textarea, textarea').first()
await input.fill(QUESTION)
await shot(page, '50-question-typed')
const t0 = Date.now()
await page.locator('.input-bar__send').click()

const milestones = [5, 10, 15, 20, 30, 45, 60, 75, 90, 120, 150, 180]
let mi = 0
let firstAnyText = null
let firstToken = null
let done = null
let lastBody = ''
while (Date.now() - t0 < 200000) {
  const s = await area()
  const el = Math.round((Date.now() - t0) / 100) / 10
  const changed = s.body !== lastBody
  lastBody = s.body
  if (changed || s.stage || notes.timeline.length < 3) {
    notes.timeline.push({ t: el, stage: s.stage, waiting: s.waiting, assistantLen: s.lastAssistantLen, msgCount: s.msgCount, sendDisabled: s.sendDisabled, bodyTail: s.body.slice(-260).replace(/\n/g, ' | ') })
  }
  if (firstAnyText === null && (s.stage || s.body !== '' && s.msgCount > 0)) firstAnyText = el
  if (firstToken === null && s.lastAssistantLen > 0) firstToken = el

  if (mi < milestones.length && el >= milestones[mi]) {
    const name = `51-answer-t${String(milestones[mi]).padStart(3, '0')}s`
    await shot(page, name)
    notes.shots.push(name)
    mi++
  }

  // 结束条件：有回答且发送按钮恢复可用、阶段消失
  if (!s.waiting && !s.stage && s.sendDisabled === false && s.lastAssistantLen > 0 && el > 2) {
    done = el
    break
  }
  await page.waitForTimeout(500)
}

await shot(page, '52-answer-final')
await shot(page, '53-answer-final-full', { fullPage: true })
const finalState = await area()
notes.firstAnySignal = firstAnyText
notes.firstToken = firstToken
notes.doneAt = done
notes.finalState = finalState
notes.console = log.console
notes.pageerror = log.pageerror
notes.requests = log.requests
saveJson('06-first-answer.json', notes)

report('=== 时间线（关键节点）===')
report(`任何回应信号：${notes.firstAnySignal ?? '无'} s`)
report(`第一段回答正文：${notes.firstToken ?? '无'} s`)
report(`看起来跑完（发送按钮恢复、阶段消失）：${notes.doneAt ?? '超过 200s 仍在跑'} s`)
report('\n=== 事件轨迹 ===')
for (const e of notes.timeline) report(`t=${e.t}s stage=${e.stage ?? '-'} waiting=${e.waiting} len=${e.assistantLen} send=${e.sendDisabled} | ${e.bodyTail.slice(0, 120)}`)
report('\n=== 最终回答 ===')
report(finalState.body)
report('\n=== 控制台/网络 ===')
report(JSON.stringify({ c: log.console.slice(0, 10), e: log.pageerror, r: log.requests.slice(0, 10) }, null, 2))
await ctx.storageState({ path: STATE })
await browser.close()
