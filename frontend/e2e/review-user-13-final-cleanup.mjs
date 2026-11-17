import { launch, saveJson, STATE, report, shot, login } from './review-user-lib.mjs'

/** 阶段 13：删掉「格式测试」笔记本，确认账号下已经没有我的任何数据。 */
const BASE = 'http://localhost:5173/'
const { browser, ctx, page, log } = await launch({ storageState: STATE })
const out = { dialogs: [] }
page.on('dialog', async (d) => { out.dialogs.push(d.message()); await d.accept() })

await page.goto(BASE, { waitUntil: 'domcontentloaded' })
await page.waitForTimeout(1500)
if (await page.evaluate(() => !!document.querySelector('.login__form'))) {
  await login(page, 'fresh25457752', 'Review#2026a')
  await page.waitForTimeout(1500)
}
if (await page.locator('.input-bar textarea, textarea').count()) {
  await page.getByRole('button', { name: '返回笔记本' }).click()
  await page.waitForTimeout(1500)
}
out.before = await page.evaluate(() => document.body.innerText.slice(0, 400))

for (let i = 1; i <= 3; i++) {
  if (!(await page.locator('.notebook-card').count())) break
  await page.locator('.notebook-card summary').first().click()
  await page.waitForTimeout(400)
  await page.locator('.notebook-card__action--danger').first().click()
  await page.waitForTimeout(1500)
}
await page.waitForTimeout(800)
await shot(page, 'A2-final-empty')
out.after = await page.evaluate(() => document.body.innerText.slice(0, 400))
report('=== 删除前 ===')
report(out.before)
report('=== 删除后 ===')
report(out.after)
report('=== 弹窗 ===')
report(JSON.stringify(out.dialogs, null, 2))
saveJson('13-final-cleanup.json', { ...out, requests: log.requests })
await browser.close()
