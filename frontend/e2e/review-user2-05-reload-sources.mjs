import { launch, shot, snapshot, saveJson, STATE } from './review-user2-lib.mjs'

/**
 * 第五步：刷新页面，看会话/消息是否还在；展开「检索到的相关片段」与「本轮流程」，
 * 确认 42 秒等来的回答到底检索到了什么。
 */
const { browser, ctx, page, log } = await launch({ storageState: STATE })
const out = {}
try {
  await page.goto('http://localhost:5173/', { waitUntil: 'networkidle' })
  await page.waitForTimeout(1200)
  out.afterReloadHome = await snapshot(page)
  await shot(page, '18-reload-home')

  await page.getByText('数据库系统原理 · 期末复习', { exact: true }).first().click()
  await page.waitForTimeout(2000)
  out.workspace = await snapshot(page)
  await shot(page, '19-reload-workspace')
  console.log('--- WORKSPACE AFTER RELOAD ---')
  console.log(out.workspace.bodyText)

  // 展开来源
  const srcSummary = page.locator('.sources__summary').first()
  if (await srcSummary.count()) {
    await srcSummary.click()
    await page.waitForTimeout(500)
  }
  const sources = await page.evaluate(() =>
    [...document.querySelectorAll('.source')].map((s) => ({
      head: s.querySelector('.source__head')?.innerText.replace(/\s+/g, ' ').trim(),
      excerpt: s.querySelector('.source__excerpt')?.innerText.replace(/\s+/g, ' ').trim(),
      full: s.querySelector('.source__content')?.innerText.replace(/\s+/g, ' ').trim(),
    })),
  )
  out.sources = sources
  await shot(page, '20-sources-expanded')

  // 展开原文（若有）
  const full = page.locator('.source__full summary').first()
  if (await full.count()) {
    await full.click()
    await page.waitForTimeout(300)
    await shot(page, '21-source-full-text')
  }

  // 展开本轮流程
  const trace = page.locator('.msg__trace-summary').first()
  if (await trace.count()) {
    await trace.click()
    await page.waitForTimeout(400)
  }
  out.trace = await page.evaluate(() => document.querySelector('.msg__trace-body')?.innerText || '')
  await shot(page, '22-trace-expanded')

  saveJson('05-reload-sources.json', { ...out, log })
  console.log('--- SOURCES ---')
  for (const s of sources) console.log(JSON.stringify(s))
  console.log('--- TRACE ---')
  console.log(out.trace)
} finally {
  await browser.close()
}
