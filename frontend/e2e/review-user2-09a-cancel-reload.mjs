import { launch, shot, STATE } from './review-user2-lib.mjs'

/** 第九步（a）：取消后再刷新，确认那条空回答会不会被存进历史。 */
const { browser, ctx, page, log } = await launch({ storageState: STATE })
try {
  await page.goto('http://localhost:5173/', { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(1800)
  await page.getByText('数据库系统原理 · 期末复习', { exact: true }).first().click()
  await page.waitForTimeout(1600)
  await page.locator('.conversation-list__item').first().click()
  await page.waitForTimeout(2200)
  const info = await page.evaluate(() => ({
    msgs: [...document.querySelectorAll('.msg')].map((m) => ({
      role: m.className.includes('msg--user') ? 'user' : 'assistant',
      len: (m.querySelector('.msg__bubble')?.innerText || '').length,
      text: (m.querySelector('.msg__bubble')?.innerText || '').slice(0, 60),
      hasTrace: Boolean(m.querySelector('.msg__trace')),
      hasSources: Boolean(m.querySelector('.sources')),
      hasCaret: Boolean(m.querySelector('.msg__caret')),
    })),
    cancelledBanner: document.querySelector('.chat-box__cancelled')?.innerText || '',
  }))
  console.log(JSON.stringify(info, null, 2))
  await shot(page, '31-after-cancel-reload')
} finally {
  await browser.close()
}
