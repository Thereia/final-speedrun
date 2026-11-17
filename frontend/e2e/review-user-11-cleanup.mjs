import { launch, saveJson, STATE, report, shot, login } from './review-user-lib.mjs'

/**
 * 阶段 11：清理。删掉我建的 2 个笔记本（连带文件），再登出。
 * 顺便记录笔记本卡片上的「⋯」菜单长什么样——新用户得先找到它才能删东西。
 */
const BASE = 'http://localhost:5173/'
const { browser, ctx, page, log } = await launch({ storageState: STATE })
const out = { steps: [] }

await page.goto(BASE, { waitUntil: 'domcontentloaded' })
await page.waitForTimeout(1500)
if (await page.evaluate(() => !!document.querySelector('.login__form'))) {
  await login(page, 'fresh25457752', 'Review#2026a')
  await page.waitForTimeout(1500)
}
// 回到列表页
if (await page.locator('.input-bar textarea, textarea').count()) {
  await page.getByRole('button', { name: '返回笔记本' }).click()
  await page.waitForTimeout(1500)
}
await shot(page, '90-list-before-cleanup')
out.listBefore = await page.evaluate(() => document.body.innerText.slice(0, 600))
report('=== 清理前列表 ===')
report(out.listBefore)

// 卡片上的 ⋯ 菜单
const card = page.locator('[class*="notebook-card"], [class*="notebooks__item"], li, article').first()
out.cardHtml = await page.evaluate(() => {
  const el = [...document.querySelectorAll('*')].find((e) => e.className && String(e.className).includes('card'))
  return el ? el.outerHTML.slice(0, 1500) : 'no card'
})
report('\n=== 卡片 DOM ===')
report(out.cardHtml)

const dots = page.getByRole('button', { name: /⋯|…|更多/ }).first()
if (await dots.count()) {
  await dots.click()
  await page.waitForTimeout(600)
  await shot(page, '91-card-menu')
  out.menu = await page.evaluate(() => document.body.innerText.slice(0, 800))
  report('\n=== 点 ⋯ 之后 ===')
  report(out.menu)
} else {
  report('\n卡片上没找到 ⋯ 按钮')
}

// 逐个删除笔记本
for (let i = 0; i < 4; i++) {
  const before = await page.evaluate(() => [...document.querySelectorAll('[class*="notebook"][class*="card"], [class*="notebooks"] li')].length)
  const delBtn = page.getByRole('button', { name: /^删除$/ }).first()
  if (!(await delBtn.count())) {
    const d = page.getByRole('button', { name: /⋯|…|更多/ }).first()
    if (await d.count()) {
      await d.first().click()
      await page.waitForTimeout(500)
    }
  }
  if (await page.getByRole('button', { name: /^删除$/ }).count()) {
    await page.getByRole('button', { name: /^删除$/ }).first().click()
    await page.waitForTimeout(800)
    // 可能弹确认
    const confirm = page.getByRole('button', { name: /确认|确定|删除/ })
    if (await confirm.count()) await confirm.last().click().catch(() => {})
    await page.waitForTimeout(1200)
    await shot(page, `92-after-delete-${i + 1}`)
  } else {
    break
  }
  const after = await page.evaluate(() => document.body.innerText.slice(0, 300))
  out.steps.push({ i, after })
  if (/还没有笔记本/.test(after)) break
}

await page.waitForTimeout(800)
await shot(page, '93-list-after-cleanup')
out.listAfter = await page.evaluate(() => document.body.innerText.slice(0, 500))
report('\n=== 清理后列表 ===')
report(out.listAfter)

// 登出
const logout = page.getByRole('button', { name: '退出' }).first()
if (await logout.count()) {
  await logout.click()
  await page.waitForTimeout(1200)
  await shot(page, '94-after-logout')
  out.afterLogout = await page.evaluate(() => document.body.innerText.slice(0, 300))
  report('\n=== 登出后 ===')
  report(out.afterLogout)
}

out.console = log.console
out.requests = log.requests
saveJson('11-cleanup.json', out)
await browser.close()
