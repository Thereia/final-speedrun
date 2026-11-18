import { launch, shot, STATE } from './review-user2-lib.mjs'

/**
 * 第九步（b）：两件事
 * 1) 精确测「刷新后恢复会话」的耗时（从 reload 开始到 5 条消息渲染出来），并列出相关请求耗时
 * 2) 在**已经出字之后**点取消，看已生成内容是否保留、服务端是否还在算（刷新后看有没有落库）
 */
const { browser, ctx, page, log } = await launch({ storageState: STATE })
const out = {}
try {
  await page.goto('http://localhost:5173/', { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(1800)
  await page.getByText('数据库系统原理 · 期末复习', { exact: true }).first().click()
  await page.waitForTimeout(1600)
  await page.locator('.conversation-list__item').first().click()
  await page.waitForTimeout(2200)
  const baseline = await page.locator('.msg').count()

  // 1) 精确 reload 计时
  const t0 = Date.now()
  await page.reload({ waitUntil: 'domcontentloaded' })
  await page.waitForFunction(
    (n) => document.querySelectorAll('.msg').length >= n,
    baseline,
    { timeout: 30000, polling: 50 },
  )
  out.reloadToMessagesMs = Date.now() - t0
  out.perf = await page.evaluate(() =>
    performance
      .getEntriesByType('resource')
      .filter((e) => e.name.includes('/api/'))
      .map((e) => ({ url: e.name.replace(location.origin, ''), ms: Math.round(e.duration), start: Math.round(e.startTime) })),
  )
  await shot(page, '32-reload-timed')

  // 2) 出字后取消
  const ta = page.locator('textarea')
  await ta.fill('用一句话说明什么是冲突可串行化。')
  const tSend = Date.now()
  await page.getByRole('button', { name: '发送' }).click()
  await page.waitForFunction(
    () => {
      const bubbles = [...document.querySelectorAll('.msg--assistant .msg__bubble')]
      return bubbles.length > 0 && bubbles[bubbles.length - 1].innerText.trim().length > 30
    },
    null,
    { timeout: 150000, polling: 300 },
  )
  out.firstTokenMs = Date.now() - tSend
  out.beforeCancelLen = await page.evaluate(
    () => [...document.querySelectorAll('.msg--assistant .msg__bubble')].pop()?.innerText.length ?? 0,
  )
  await shot(page, '33-mid-stream-before-cancel')
  await page.getByRole('button', { name: '取消' }).click()
  await page.waitForTimeout(1200)
  out.afterCancel = await page.evaluate(() => {
    const bubbles = [...document.querySelectorAll('.msg--assistant .msg__bubble')]
    return {
      len: bubbles[bubbles.length - 1]?.innerText.length ?? 0,
      caret: Boolean(document.querySelector('.msg__caret')),
      banner: document.querySelector('.chat-box__cancelled')?.innerText || '',
      sendVisible: [...document.querySelectorAll('button')].some((b) => b.innerText.trim() === '发送'),
      sendDisabled: [...document.querySelectorAll('button')].find((b) => b.innerText.trim() === '发送')?.disabled,
    }
  })
  await shot(page, '34-mid-stream-after-cancel')
  await page.waitForTimeout(4000)
  out.afterCancel4s = await page.evaluate(() => {
    const bubbles = [...document.querySelectorAll('.msg--assistant .msg__bubble')]
    return { len: bubbles[bubbles.length - 1]?.innerText.length ?? 0 }
  })
  await shot(page, '35-cancel-4s-later')

  // 刷新看服务端有没有把半截回答落库
  await page.reload({ waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(2500)
  out.persisted = await page.evaluate(() => ({
    msgs: [...document.querySelectorAll('.msg')].map((m) => ({
      role: m.className.includes('msg--user') ? 'user' : 'assistant',
      len: (m.querySelector('.msg__bubble')?.innerText || '').length,
      head: (m.querySelector('.msg__bubble')?.innerText || '').slice(0, 50),
    })),
    banner: document.querySelector('.chat-box__cancelled')?.innerText || '',
  }))
  await shot(page, '36-after-cancel-reload2')
  console.log(JSON.stringify(out, null, 2))
} finally {
  await browser.close()
}
