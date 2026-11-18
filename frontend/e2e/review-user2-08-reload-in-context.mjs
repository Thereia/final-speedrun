import { launch, shot, STATE } from './review-user2-lib.mjs'

/**
 * 第八步：真正的「刷新」测试——在同一浏览器上下文里进入工作区、点开历史会话，
 * 然后 page.reload()，确认刷新后是否自动恢复当前会话与消息。
 * （上一轮 05 用的是全新上下文，localStorage 里没有会话指针，不能作为 bug 证据。）
 */
const { browser, ctx, page, log } = await launch({ storageState: STATE })
const out = {}
try {
  await page.goto('http://localhost:5173/', { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(1800)
  await page.getByText('数据库系统原理 · 期末复习', { exact: true }).first().click()
  await page.waitForTimeout(1500)
  await page.locator('.conversation-list__item').first().click()
  await page.waitForTimeout(2000)
  out.before = await page.evaluate(() => ({
    msgCount: document.querySelectorAll('.msg').length,
    activeConv: Boolean(document.querySelector('.conversation-list__item--active')),
    stored: Object.fromEntries(Object.entries(localStorage).filter(([k]) => k.startsWith('chat_conversation_id') || k === 'notebook_active_id')),
  }))
  await shot(page, '29-before-reload')

  const t0 = Date.now()
  await page.reload({ waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(3500)
  out.reloadMs = Date.now() - t0
  out.after = await page.evaluate(() => ({
    msgCount: document.querySelectorAll('.msg').length,
    activeConv: Boolean(document.querySelector('.conversation-list__item--active')),
    emptyHint: document.querySelector('.message-list__empty')?.innerText || '',
    convTitles: [...document.querySelectorAll('.conversation-list__item-title')].map((e) => e.innerText),
  }))
  await shot(page, '30-after-reload-in-context')
  console.log(JSON.stringify(out, null, 2))
  console.log('API tail', log.api.slice(-6).join('\n'))
} finally {
  await browser.close()
}
