import path from 'node:path'
import { launch, shot, snapshot, saveJson, STATE, logEvent } from './review-user2-lib.mjs'

/**
 * 第三步：新建笔记本 → 上传课程材料。记录每一步耗时与界面反馈。
 */
const FIXTURE = path.resolve('e2e/review-user2-数据库系统原理-期末复习提纲.docx')
const { browser, ctx, page, log } = await launch({ storageState: STATE })
const out = {}
try {
  await page.goto('http://localhost:5173/', { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(1200)

  // 新建
  await page.getByRole('button', { name: '新建笔记本' }).first().click()
  await page.waitForTimeout(300)
  await shot(page, '04-create-form')
  out.createForm = await snapshot(page)
  console.log('CREATE FORM TEXT:', out.createForm.bodyText.slice(0, 300))

  await page.locator('#new-notebook-title').fill('数据库系统原理 · 期末复习')
  const tCreate = Date.now()
  await page.getByRole('button', { name: '创建', exact: true }).click()
  await page.waitForTimeout(2500)
  out.createMs = Date.now() - tCreate
  out.workspace = await snapshot(page)
  await shot(page, '05-workspace-empty')
  console.log('--- WORKSPACE ---')
  console.log(out.workspace.bodyText)
  console.log('--- BUTTONS ---')
  console.log(out.workspace.buttons.join('\n'))

  // 上传
  const tUp = Date.now()
  await page.locator('input[type="file"]').setInputFiles(FIXTURE)
  let progressSeen = []
  for (let i = 0; i < 60; i++) {
    await page.waitForTimeout(500)
    const st = await page.evaluate(() => {
      const drop = document.querySelector('.file-panel__dropzone')?.innerText || ''
      const fb = document.querySelector('.file-panel__feedback')?.innerText || ''
      const items = [...document.querySelectorAll('.file-panel__item')].map((e) => e.innerText.replace(/\s+/g, ' ').trim())
      return { drop, fb, items, count: document.querySelector('.file-panel__count')?.innerText }
    })
    progressSeen.push({ t: Date.now() - tUp, ...st })
    if (st.items.length > 0 && !st.drop.includes('上传中')) break
  }
  out.uploadMs = Date.now() - tUp
  out.uploadTimeline = progressSeen.filter((p, i) => i === 0 || p.drop !== progressSeen[i - 1].drop || p.items.length !== progressSeen[i - 1].items.length)
  await shot(page, '06-after-upload')
  out.afterUpload = await snapshot(page)
  await page.waitForTimeout(4500) // 让成功提示自然消失，看消失后还剩什么
  await shot(page, '07-upload-feedback-gone')

  saveJson('03-notebook-upload.json', { ...out, log })
  console.log('CREATE_MS', out.createMs, 'UPLOAD_MS', out.uploadMs)
  console.log('TIMELINE', JSON.stringify(out.uploadTimeline, null, 2))
  console.log('--- AFTER UPLOAD ---')
  console.log(out.afterUpload.bodyText)
  logEvent('notebook_upload', { createMs: out.createMs, uploadMs: out.uploadMs })
} finally {
  await browser.close()
}
