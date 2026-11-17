import { launch, shot, saveJson, STATE, report, timer } from './review-user-lib.mjs'
import fs from 'node:fs'

/**
 * 阶段 5：上传 docx。
 * 像用户一样点「点击或拖拽上传 PDF / DOCX」→ 在文件选择框里选文件。
 * 记录：从选完文件到文件出现在列表里用了多久、中间有没有进度、报错。
 */
const BASE = 'http://localhost:5173/'
const DOCX = 'E:\\code\\final-speedrun\\frontend\\shots\\review-user\\_data\\数据库事务复习提纲.docx'
const { browser, ctx, page, log } = await launch({ storageState: STATE })
const notes = { file: DOCX, sizeKB: Math.round(fs.statSync(DOCX).size / 1024), poll: [] }
const T = timer()

await page.goto(BASE, { waitUntil: 'domcontentloaded' })
await page.waitForTimeout(1200)
await page.getByText('数据库事务复习').click()
await page.waitForTimeout(1200)

const panelText = () =>
  page.evaluate(() => document.querySelector('.file-panel')?.innerText ?? document.body.innerText.slice(0, 800))

// 点击上传区，走真实的「文件选择框」流程
const chooserPromise = page.waitForEvent('filechooser', { timeout: 5000 }).catch(() => null)
await page.locator('.file-panel__dropzone').click()
const chooser = await chooserPromise
notes.usedFileChooser = !!chooser
if (chooser) {
  await chooser.setFiles(DOCX)
} else {
  await page.locator('input[type="file"]').setInputFiles(DOCX)
}
const tUpload = Date.now()
await shot(page, '40-upload-just-selected')

// 每 400ms 采一次文件面板文字，直到出现文件条目或超时
const deadline = Date.now() + 90000
let appearedAt = null
while (Date.now() < deadline) {
  const text = await panelText()
  const count = await page.evaluate(() => document.querySelectorAll('.file-item, [class*="file-item"], [class*="file-row"]').length)
  notes.poll.push({ t: Math.round((Date.now() - tUpload) / 100) / 10, text: text.replace(/\s+/g, ' ').slice(0, 200), items: count })
  if (count > 0 && appearedAt === null) {
    appearedAt = Date.now() - tUpload
    await shot(page, '41-upload-appeared')
  }
  if (count > 0 && !notes.doneAt) {
    const done = await page.evaluate(() => !/解析中|上传中|处理中|进度/.test(document.querySelector('.file-panel')?.innerText ?? ''))
    if (done) {
      notes.doneAt = Date.now() - tUpload
      break
    }
  }
  await page.waitForTimeout(400)
}
notes.appearedMs = appearedAt
notes.doneMs = notes.doneAt ?? null
await shot(page, '42-upload-done')
await shot(page, '43-upload-done-full', { fullPage: true })
notes.finalPanel = await panelText()
notes.finalBody = await page.evaluate(() => document.body.innerText)

report('=== 上传结果 ===')
report(`文件 ${notes.sizeKB} KB，走了文件选择框：${notes.usedFileChooser}`)
report(`出现在列表：${notes.appearedMs ? notes.appearedMs + ' ms' : '未出现'}`)
report(`看起来处理完成：${notes.doneMs ? notes.doneMs + ' ms' : '轮询超时（90s 内没见到明确完成态）'}`)
report('--- 最终文件面板 ---')
report(notes.finalPanel)
report('--- 采样轨迹（前 12 条）---')
report(JSON.stringify(notes.poll.slice(0, 12), null, 2))
report('--- 采样轨迹（后 6 条）---')
report(JSON.stringify(notes.poll.slice(-6), null, 2))

notes.console = log.console
notes.pageerror = log.pageerror
notes.requests = log.requests
saveJson('05-upload.json', notes)
await ctx.storageState({ path: STATE })
report('\n=== 控制台 ===')
report(JSON.stringify({ c: log.console, e: log.pageerror, r: log.requests }, null, 2))
await browser.close()
