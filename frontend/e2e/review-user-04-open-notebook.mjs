import { launch, shot, visibleSnapshot, saveJson, STATE, report } from './review-user-lib.mjs'
import fs from 'node:fs'

/**
 * 阶段 4：进入笔记本 → 找到上传入口 → 上传自己写的 docx。
 * 全程记录：点了哪些按钮、上传耗时、界面给了什么反馈（进度？解析状态？）。
 */
const BASE = 'http://localhost:5173/'
const DOCX = 'E:\\code\\final-speedrun\\frontend\\shots\\review-user\\_data\\数据库事务复习提纲.docx'
const { browser, ctx, page, log } = await launch({ storageState: STATE })
const notes = { file: DOCX, size: fs.statSync(DOCX).size }

await page.goto(BASE, { waitUntil: 'domcontentloaded' })
await page.waitForTimeout(1200)

// 点笔记本卡片
await page.getByText('数据库事务复习').click()
await page.waitForTimeout(1500)
await shot(page, '30-notebook-open')
await shot(page, '31-notebook-open-full', { fullPage: true })
notes.inside = await visibleSnapshot(page)
report('=== 进入笔记本后 ===')
report(`URL: ${notes.inside.url}`)
report(notes.inside.bodyText)
report('--- 按钮 ---')
report(JSON.stringify(notes.inside.buttons, null, 2))
report('--- 输入框 ---')
report(JSON.stringify(notes.inside.inputs, null, 2))
notes.clicks = await page.evaluate(() =>
  [...document.querySelectorAll('button,[role="button"],label[for],[class*="upload"],[class*="drop"]')]
    .filter((e) => e.getBoundingClientRect().height > 0)
    .map((e) => ({ tag: e.tagName.toLowerCase(), cls: typeof e.className === 'string' ? e.className.slice(0, 50) : null, text: (e.innerText || '').trim().slice(0, 40) }))
)
report('--- 可见可点元素 ---')
report(JSON.stringify(notes.clicks, null, 2))
notes.fileInputs = await page.evaluate(() =>
  [...document.querySelectorAll('input[type="file"]')].map((e) => ({ accept: e.getAttribute('accept'), multiple: e.multiple }))
)
report('--- file input ---')
report(JSON.stringify(notes.fileInputs, null, 2))

saveJson('04-notebook-open.json', notes)
await ctx.storageState({ path: STATE })
await browser.close()
