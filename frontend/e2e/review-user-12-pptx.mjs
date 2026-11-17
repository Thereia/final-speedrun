import { launch, saveJson, STATE, report, shot, login } from './review-user-lib.mjs'

/**
 * 阶段 12：格式测试。学生课件大多是 PPT/PDF，这里试试把 .pptx 拖进去会怎样。
 * 界面提示只写了「PDF / DOCX」，所以要验证：真的不支持，还是只是没写？
 * 用 setInputFiles 模拟拖拽（绕过 accept 过滤），看服务端/前端给什么反馈。
 */
const BASE = 'http://localhost:5173/'
const PPTX = 'E:\\code\\final-speedrun\\frontend\\shots\\review-user\\_data\\操作系统课件.pptx'
const { browser, ctx, page, log } = await launch({ storageState: STATE })
const out = {}
page.on('dialog', async (d) => { out.dialog = { type: d.type(), message: d.message() }; await d.dismiss() })

await page.goto(BASE, { waitUntil: 'domcontentloaded' })
await page.waitForTimeout(1500)
if (await page.evaluate(() => !!document.querySelector('.login__form'))) {
  await login(page, 'fresh25457752', 'Review#2026a')
  await page.waitForTimeout(1500)
}
if (await page.locator('.input-bar textarea, textarea').count()) {
  await page.getByRole('button', { name: '返回笔记本' }).click()
  await page.waitForTimeout(1200)
}

// 建一个临时笔记本做格式测试
await page.getByRole('button', { name: '新建笔记本' }).first().click()
await page.waitForTimeout(600)
await page.locator('input[type="text"]').first().fill('格式测试')
await page.getByRole('button', { name: /^创建$/ }).first().click()
await page.waitForTimeout(1500)
await shot(page, 'A0-format-notebook-created')
await page.getByText('格式测试', { exact: true }).first().click()
await page.waitForTimeout(1500)

out.accept = await page.getAttribute('input[type="file"]', 'accept')

// 模拟拖拽：直接把 pptx 塞进 file input
await page.locator('input[type="file"]').setInputFiles(PPTX)
await page.waitForTimeout(3000)
await shot(page, 'A1-pptx-upload-attempt')
out.afterPptx = await page.evaluate(() => ({
  panel: document.querySelector('.file-panel')?.innerText?.replace(/\n/g, ' | ') ?? null,
  body: document.body.innerText.slice(0, 700),
}))
report('=== 上传 .pptx 之后 ===')
report(`file input accept = ${out.accept}`)
report(JSON.stringify(out.afterPptx, null, 2))

// 如果真传上去了，看它能不能被解析/检索；不行就记下提示
out.errors = { console: log.console, requests: log.requests }
report('\n=== 控制台/网络 ===')
report(JSON.stringify(out.errors, null, 2))

saveJson('12-pptx.json', out)
await ctx.storageState({ path: STATE })
await browser.close()
