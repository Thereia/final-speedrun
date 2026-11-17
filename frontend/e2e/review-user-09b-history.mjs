import { launch, saveJson, STATE, report, shot, login } from './review-user-lib.mjs'

/**
 * 阶段 9b：刷新/重新登录后，历史会话到底能不能打开。
 * 这次明确点左侧会话列表里的那条「实验三的评分…」，而不是「新对话」按钮。
 */
const BASE = 'http://localhost:5173/'
const { browser, ctx, page, log } = await launch({ storageState: STATE })
const out = {}

await page.goto(BASE, { waitUntil: 'domcontentloaded' })
await page.waitForTimeout(1500)
if (await page.evaluate(() => !!document.querySelector('.login__form'))) {
  await login(page, 'fresh25457752', 'Review#2026a')
  await page.waitForTimeout(1500)
}
if (!(await page.locator('.input-bar textarea, textarea').count())) {
  await page.getByText('数据库事务复习', { exact: true }).first().click()
  await page.waitForTimeout(1500)
}

out.listHtml = await page.evaluate(() => {
  const el = document.querySelector('[class*="conversation-list"]')
  return el ? el.outerHTML.slice(0, 2500) : 'no list'
})
report('=== 会话列表 DOM ===')
report(out.listHtml)

// 明确点那条标题
const target = page.getByText('实验三的评分是怎么构成的？迟交怎么扣分？').last()
report(`匹配到的条目数：${await page.getByText('实验三的评分是怎么构成的？迟交怎么扣分？').count()}`)
await target.click()
await page.waitForTimeout(3000)
await shot(page, '75-open-history')
out.afterClick = await page.evaluate(() => ({
  userMsgs: [...document.querySelectorAll('.msg--user')].map((e) => e.innerText.trim().slice(0, 60)),
  assistantCount: document.querySelectorAll('.msg--assistant').length,
  body: document.body.innerText.slice(0, 1200),
}))
report('\n=== 点开历史会话后 ===')
report(JSON.stringify(out.afterClick, null, 2))

saveJson('09b-history.json', { ...out, console: log.console, requests: log.requests })
await ctx.storageState({ path: STATE })
await browser.close()
