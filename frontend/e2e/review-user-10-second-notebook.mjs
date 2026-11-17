import { launch, saveJson, STATE, report, shot, login } from './review-user-lib.mjs'
import { ask } from './review-user-ask.mjs'

/**
 * 阶段 10：开第二个笔记本，看容器之间是否隔离。
 * 关注：新建要几步、空白笔记本长什么样、没有文件时提问它会怎么答、
 *       切回第一个笔记本时文件和会话是否都还在。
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
  await page.waitForTimeout(1200)
}

// 回到笔记本列表
const tBack = Date.now()
await page.getByRole('button', { name: '返回笔记本' }).click()
await page.waitForTimeout(1500)
out.backMs = Date.now() - tBack
await shot(page, '80-notebook-list')

// 新建第二个
await page.getByRole('button', { name: '新建笔记本' }).first().click()
await page.waitForTimeout(700)
await page.locator('input[name="new-notebook-title"], input[type="text"]').first().fill('操作系统·第二个笔记本')
await shot(page, '81-second-notebook-filled')
const tCreate = Date.now()
await page.getByRole('button', { name: /^创建$/ }).first().click()
await page.waitForTimeout(2000)
out.createMs = Date.now() - tCreate
await shot(page, '82-second-notebook-created')

out.listAfterCreate = await page.evaluate(() => document.body.innerText.slice(0, 800))
report('=== 建第二个笔记本后（列表页）===')
report(out.listAfterCreate)

// 打开第二个
await page.getByText('操作系统·第二个笔记本', { exact: true }).first().click()
await page.waitForTimeout(1800)
await shot(page, '83-second-notebook-inside')
out.secondInside = await page.evaluate(() => document.body.innerText.slice(0, 900))
report('\n=== 第二个笔记本内部（应为空）===')
report(out.secondInside)

// 空笔记本里提一个和第一个笔记本文件无关的问题
const r = await ask(page, '我这里一个文件都没有，你现在能帮我做什么？', { prefix: '84-empty-ask', maxWaitMs: 150000 })
report('\n=== 空白笔记本里的提问 ===')
report(`首字 ${r.firstToken ?? '无'}s，结束 ${JSON.stringify(r.terminal)}`)
report(r.final.lastAssistantText.slice(0, 1200))
await shot(page, '85-empty-answer-full', { fullPage: true })

// 切回第一个笔记本，检查隔离
await page.getByRole('button', { name: '返回笔记本' }).click()
await page.waitForTimeout(1500)
await page.getByText('数据库事务复习', { exact: true }).first().click()
await page.waitForTimeout(2000)
await shot(page, '86-back-to-first')
out.firstNotebookAfter = await page.evaluate(() => document.body.innerText.slice(0, 1000))
report('\n=== 切回第一个笔记本 ===')
report(out.firstNotebookAfter)

saveJson('10-second-notebook.json', { ...out, ask: r, console: log.console, requests: log.requests })
await ctx.storageState({ path: STATE })
await browser.close()
