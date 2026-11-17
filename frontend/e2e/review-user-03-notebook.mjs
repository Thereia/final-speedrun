import { launch, shot, visibleSnapshot, saveJson, STATE, report, DATA_DIR } from './review-user-lib.mjs'
import path from 'node:path'

/**
 * 阶段 3：建第一个「笔记本」。
 * 先点「新建笔记本」，把出现的界面原样记下来（可能是弹窗 / 内联输入 / 直接跳转），
 * 再填名字进去。若遇到浏览器原生 prompt，则接受并记下文案。
 */
const BASE = 'http://localhost:5173/'
const { browser, ctx, page, log } = await launch({ storageState: STATE })
const notes = { dialogs: [] }

page.on('dialog', async (d) => {
  notes.dialogs.push({ type: d.type(), message: d.message() })
  await d.accept('数据库事务复习')
})

await page.goto(BASE, { waitUntil: 'domcontentloaded' })
await page.waitForTimeout(1500)
notes.before = await visibleSnapshot(page)
report('=== 登录态进入后 ===')
report(`URL: ${notes.before.url}`)
report(notes.before.bodyText)
await shot(page, '20-home-empty')

// 点「新建笔记本」
await page.getByRole('button', { name: '新建笔记本' }).first().click()
await page.waitForTimeout(1000)
await shot(page, '21-after-click-new-notebook')
notes.afterClick = await visibleSnapshot(page)
report('\n=== 点了「新建笔记本」之后 ===')
report(notes.afterClick.bodyText)
report('--- 输入框 ---')
report(JSON.stringify(notes.afterClick.inputs, null, 2))
report('--- 按钮 ---')
report(JSON.stringify(notes.afterClick.buttons, null, 2))

// 不管它是什么形态，找输入框填名字
const modalInput = page.locator('input[type="text"], input:not([type]), textarea').first()
const hasInput = await modalInput.count()
notes.notebookCreateUI = hasInput ? 'inline-input' : 'no-visible-input'
if (hasInput) {
  await modalInput.fill('数据库事务复习')
  await shot(page, '22-notebook-name-filled')
  // 找确认按钮：优先「创建 / 确定 / 保存」
  const confirm = page.getByRole('button', { name: /创建|确定|保存|建立/ }).first()
  if (await confirm.count()) {
    await confirm.click()
  } else {
    await page.keyboard.press('Enter')
  }
}

await page.waitForTimeout(2500)
await shot(page, '23-notebook-created')
await shot(page, '24-notebook-created-full', { fullPage: true })
notes.afterCreate = await visibleSnapshot(page)
report('\n=== 笔记本创建后 ===')
report(`URL: ${notes.afterCreate.url}`)
report(notes.afterCreate.bodyText)
report('--- 按钮 ---')
report(JSON.stringify(notes.afterCreate.buttons, null, 2))
report('--- 输入框 ---')
report(JSON.stringify(notes.afterCreate.inputs, null, 2))
report('--- 文件输入 ---')
notes.fileInputs = await page.evaluate(() =>
  [...document.querySelectorAll('input[type="file"]')].map((e) => ({ accept: e.getAttribute('accept'), multiple: e.multiple, hidden: e.offsetParent === null }))
)
report(JSON.stringify(notes.fileInputs, null, 2))

notes.dialogsSeen = notes.dialogs
notes.console = log.console
notes.pageerror = log.pageerror
notes.requests = log.requests
saveJson('03-notebook.json', notes)
await ctx.storageState({ path: STATE })
report('\n=== 控制台 ===')
report(JSON.stringify({ c: log.console, e: log.pageerror, r: log.requests }, null, 2))

await browser.close()
