import { launch, shot, STATE } from './review-user2-lib.mjs'

/** 第九步（c）：只测「刷新 → 消息渲染」耗时，3 次取中位数；同时记录 DOMContentLoaded。 */
const { browser, ctx, page } = await launch({ storageState: STATE })
const runs = []
try {
  await page.goto('http://localhost:5173/', { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(1800)
  await page.getByText('数据库系统原理 · 期末复习', { exact: true }).first().click()
  await page.waitForTimeout(1500)
  await page.locator('.conversation-list__item').first().click()
  await page.waitForTimeout(2000)
  const baseline = await page.locator('.msg').count()
  for (let i = 0; i < 3; i++) {
    const t0 = Date.now()
    await page.reload({ waitUntil: 'domcontentloaded' })
    const dcl = Date.now() - t0
    await page.waitForFunction((n) => document.querySelectorAll('.msg').length >= n, baseline, {
      timeout: 30000,
      polling: 25,
    })
    runs.push({ run: i + 1, dclMs: dcl, messagesMs: Date.now() - t0, baseline })
    await page.waitForTimeout(1500)
  }
  const perf = await page.evaluate(() =>
    performance
      .getEntriesByType('resource')
      .filter((e) => e.name.includes('/api/'))
      .map((e) => ({ url: e.name.replace(location.origin, ''), ms: Math.round(e.duration), start: Math.round(e.startTime) })),
  )
  await shot(page, '37-reload-timing-final')
  console.log(JSON.stringify({ runs, perf }, null, 2))
} finally {
  await browser.close()
}
