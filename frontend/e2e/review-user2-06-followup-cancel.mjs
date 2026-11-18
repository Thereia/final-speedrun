import { launch, shot, saveJson, STATE, logEvent } from './review-user2-lib.mjs'

/**
 * 第六步：同一会话里追问（测多轮上下文），再发一题 3 秒后取消（测取消反馈）。
 */
const Q2 = '两段锁协议 2PL 和严格 2PL 有什么区别？2PL 能避免死锁吗？按考试的答法给我。'
const { browser, ctx, page, log } = await launch({ storageState: STATE })
const out = { q2: Q2, samples: [] }
try {
  await page.goto('http://localhost:5173/', { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(1000)
  await page.getByText('数据库系统原理 · 期末复习', { exact: true }).first().click()
  await page.waitForTimeout(1200)
  await page.locator('.conversation-list__item').first().click()
  await page.waitForTimeout(1500)

  const ta = page.locator('textarea')
  await ta.fill(Q2)
  const t0 = Date.now()
  await page.getByRole('button', { name: '发送' }).click()
  let firstToken = null
  let done = null
  let shot15 = false
  for (let i = 0; i < 160; i++) {
    await page.waitForTimeout(500)
    const el = Date.now() - t0
    const st = await page.evaluate(() => {
      const waiting = document.querySelector('.chat-box__waiting')?.innerText.replace(/\s+/g, ' ').trim() || ''
      const msgs = [...document.querySelectorAll('.msg--assistant .msg__bubble')]
      const last = msgs[msgs.length - 1]
      return { waiting, len: last ? last.innerText.length : 0, count: document.querySelectorAll('.msg').length }
    })
    out.samples.push({ t: el, waiting: st.waiting, len: st.len })
    if (!firstToken && st.len > 0 && st.count >= 4) firstToken = el
    if (!shot15 && el >= 15000) { shot15 = true; await shot(page, '23-followup-wait-15s') }
    if (!st.waiting && st.count >= 4) { done = el; break }
  }
  out.firstToken = firstToken
  out.done = done
  await page.waitForTimeout(1200)
  await shot(page, '24-followup-answer')
  out.answer = await page.locator('.msg--assistant .msg__bubble').last().innerText()
  out.sourcesCount = await page.locator('.msg--assistant').last().locator('.source').count()

  // 取消测试
  await ta.fill('再帮我出一道关于死锁检测的计算题')
  await page.getByRole('button', { name: '发送' }).click()
  await page.waitForTimeout(3000)
  await shot(page, '25-before-cancel')
  await page.getByRole('button', { name: '取消' }).click()
  await page.waitForTimeout(1500)
  out.cancelState = await page.evaluate(() => ({
    cancelled: document.querySelector('.chat-box__cancelled')?.innerText || '',
    waiting: document.querySelector('.chat-box__waiting')?.innerText || '',
    msgCount: document.querySelectorAll('.msg').length,
    lastText: [...document.querySelectorAll('.msg')].pop()?.innerText.slice(0, 200) || '',
    sendVisible: [...document.querySelectorAll('button')].some((b) => b.innerText.trim() === '发送'),
  }))
  await shot(page, '26-after-cancel')
  await page.waitForTimeout(2500)
  out.cancelStateLater = await page.evaluate(() => ({
    cancelled: document.querySelector('.chat-box__cancelled')?.innerText || '',
    msgCount: document.querySelectorAll('.msg').length,
    lastText: [...document.querySelectorAll('.msg')].pop()?.innerText.slice(0, 200) || '',
  }))
  await shot(page, '27-cancel-3s-later')

  saveJson('06-followup-cancel.json', { ...out, log })
  console.log('FIRST_TOKEN', firstToken, 'DONE', done)
  console.log('--- ANSWER 2 ---')
  console.log(out.answer)
  console.log('SOURCES IN BUBBLE', out.sourcesCount)
  console.log('CANCEL', JSON.stringify(out.cancelState, null, 2))
  console.log('CANCEL LATER', JSON.stringify(out.cancelStateLater, null, 2))
  logEvent('followup_cancel', { firstToken, done })
} finally {
  await browser.close()
}
