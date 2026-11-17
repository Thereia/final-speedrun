import { launch, saveJson, STATE, report, shot, login } from './review-user-lib.mjs'

/**
 * 阶段 11b：清理（修正版）。删除入口是卡片右上角的「⋯」，DOM 里是一个 <details><summary>，不是 button。
 * 删完两个笔记本，登出，并核对列表为空。
 */
const BASE = 'http://localhost:5173/'
const { browser, ctx, page, log } = await launch({ storageState: STATE })
const out = { dialogs: [], rounds: [] }
page.on('dialog', async (d) => {
  out.dialogs.push({ type: d.type(), message: d.message() })
  await d.accept()
})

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

for (let i = 1; i <= 3; i++) {
  const cardCount = await page.locator('.notebook-card').count()
  if (!cardCount) break
  await page.locator('.notebook-card summary').first().click()
  await page.waitForTimeout(500)
  await shot(page, `95-card-menu-${i}`)
  const del = page.locator('.notebook-card__action--danger').first()
  if (!(await del.count())) {
    out.rounds.push({ i, error: '菜单里没有删除项' })
    break
  }
  const title = await page.evaluate(() => document.querySelector('.notebook-card__title')?.textContent?.trim())
  await del.click()
  await page.waitForTimeout(1500)
  await shot(page, `96-after-delete-${i}`)
  out.rounds.push({ i, deleted: title, bodyAfter: (await page.evaluate(() => document.body.innerText.slice(0, 300))) })
}

await page.waitForTimeout(800)
await shot(page, '97-list-after-cleanup')
out.finalList = await page.evaluate(() => document.body.innerText.slice(0, 500))
report('=== 删除过程 ===')
report(JSON.stringify(out.rounds, null, 2))
report('=== 弹窗 ===')
report(JSON.stringify(out.dialogs, null, 2))
report('=== 清理后 ===')
report(out.finalList)

const logout = page.getByRole('button', { name: '退出' }).first()
if (await logout.count()) {
  await logout.click()
  await page.waitForTimeout(1200)
  await shot(page, '98-logged-out')
}
saveJson('11b-cleanup.json', { ...out, console: log.console, requests: log.requests })
await browser.close()
