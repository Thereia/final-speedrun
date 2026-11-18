import { launch, shot, snapshot, saveJson, STATE, logEvent } from './review-user2-lib.mjs'

/**
 * 第四步：第一次提问。全程记录等待体验：
 * - 阶段文案怎么变、计时器怎么走、能不能取消
 * - 首字多久到、整段多久结束
 * - 等的时候我在界面上还能看到什么
 */
const QUESTION = '这次期末考试的题型、各题型分值分布、考试范围分别是什么？哪些章节不考？'
const { browser, ctx, page, log } = await launch({ storageState: STATE })
const out = { question: QUESTION, samples: [] }
try {
  await page.goto('http://localhost:5173/', { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(1500)
  // 进入笔记本
  await page.getByText('数据库系统原理 · 期末复习', { exact: true }).first().click()
  await page.waitForTimeout(1500)
  await shot(page, '08-before-ask')

  const ta = page.locator('textarea')
  await ta.fill(QUESTION)
  await shot(page, '09-typed-question')
  const t0 = Date.now()
  await page.getByRole('button', { name: '发送' }).click()

  let firstStageAt = null
  let firstTokenAt = null
  let doneAt = null
  let shot10 = false
  let shot20 = false
  let shot30 = false
  let shot45 = false
  let shot60 = false

  for (let i = 0; i < 200; i++) {
    await page.waitForTimeout(500)
    const el = Date.now() - t0
    const st = await page.evaluate(() => {
      const waiting = document.querySelector('.chat-box__waiting')?.innerText.replace(/\s+/g, ' ').trim() || ''
      const cancel = [...document.querySelectorAll('button')].some((b) => b.innerText.trim() === '取消')
      const msgs = [...document.querySelectorAll('.msg--assistant .msg__bubble')]
      const last = msgs[msgs.length - 1]
      const content = last ? last.innerText : ''
      const src = document.querySelector('.sources__summary')?.innerText || ''
      const chips = [...document.querySelectorAll('.chip')].map((c) => c.innerText)
      const status = document.querySelector('.chat-box__interrupted, .chat-box__error, .chat-box__cancelled')?.innerText || ''
      const stage = document.querySelector('.chat-box')?.getAttribute('data-stage') || ''
      return { waiting, cancel, len: content.length, head: content.slice(0, 80), src, chips, status, stage }
    })
    out.samples.push({ t: el, ...st })
    if (st.waiting && !firstStageAt) firstStageAt = el
    if (st.len > 0 && !firstTokenAt) {
      firstTokenAt = el
      await shot(page, '10-first-token')
    }
    if (!shot10 && el >= 10000) { shot10 = true; await shot(page, '11-wait-10s') }
    if (!shot20 && el >= 20000) { shot20 = true; await shot(page, '12-wait-20s') }
    if (!shot30 && el >= 30000) { shot30 = true; await shot(page, '13-wait-30s') }
    if (!shot45 && el >= 45000) { shot45 = true; await shot(page, '14-wait-45s') }
    if (!shot60 && el >= 60000) { shot60 = true; await shot(page, '15-wait-60s') }
    if (!st.waiting && !st.cancel && st.len > 0) {
      // 再等 1.5s 确认不是阶段间隙
      await page.waitForTimeout(1500)
      const still = await page.evaluate(() => ({
        waiting: document.querySelector('.chat-box__waiting')?.innerText || '',
        streaming: Boolean(document.querySelector('.msg__caret')),
        len: document.querySelectorAll('.msg--assistant .msg__bubble').length,
      }))
      if (!still.waiting && !still.streaming) {
        doneAt = Date.now() - t0
        break
      }
    }
    if (el > 100000) break
  }

  out.firstStageAt = firstStageAt
  out.firstTokenAt = firstTokenAt
  out.doneAt = doneAt
  out.totalMs = Date.now() - t0

  // 最终状态
  const final = await page.evaluate(() => {
    const arts = [...document.querySelectorAll('.msg--assistant')]
    const last = arts[arts.length - 1]
    return {
      answer: last?.querySelector('.msg__bubble')?.innerText || '',
      html: last?.querySelector('.msg__bubble')?.innerHTML?.slice(0, 4000) || '',
      sourcesSummary: last?.querySelector('.sources__summary')?.innerText || '',
      sources: [...(last?.querySelectorAll('.source') || [])].map((s) => s.innerText.replace(/\s+/g, ' ').trim()),
      trace: last?.querySelector('.msg__trace')?.innerText || '',
      chips: [...(last?.querySelectorAll('.chip') || [])].map((c) => c.innerText),
      time: last?.querySelector('.msg__time')?.innerText || '',
      waitingVisible: Boolean(document.querySelector('.chat-box__waiting')),
    }
  })
  out.final = final
  await shot(page, '16-answer-final')
  await page.evaluate(() => {
    const el = document.querySelector('.message-list')
    if (el) el.scrollTop = 0
  })
  await page.waitForTimeout(400)
  await shot(page, '17-answer-top')

  saveJson('04-ask1.json', { ...out, log })
  console.log('FIRST_STAGE', firstStageAt, 'FIRST_TOKEN', firstTokenAt, 'DONE', doneAt)
  console.log('--- ANSWER ---')
  console.log(final.answer)
  console.log('--- SOURCES ---', final.sourcesSummary)
  console.log(final.sources.join('\n'))
  console.log('--- TRACE ---', final.trace)
  console.log('--- CHIPS ---', final.chips)
  console.log('--- STAGE SAMPLES ---')
  const stageShots = []
  let prev = ''
  for (const s of out.samples) {
    const w = s.waiting
    if (w !== prev) { stageShots.push(`${(s.t / 1000).toFixed(1)}s: ${w}`); prev = w }
  }
  console.log(stageShots.join('\n'))
  console.log('console', log.console.slice(0, 8))
  logEvent('ask1', { firstTokenAt, doneAt, len: final.answer.length })
} finally {
  await browser.close()
}
