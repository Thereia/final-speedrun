import { launch, shot, snapshot, saveJson, STATE } from './review-user2-lib.mjs'

/**
 * 第五步（b）：刷新后点历史会话，看消息能否召回；展开来源与流程，确认检索命中内容。
 * 顺带记录：会话条目有没有删除/重命名入口、有没有搜索框。
 */
const { browser, ctx, page, log } = await launch({ storageState: STATE })
const out = {}
try {
  await page.goto('http://localhost:5173/', { waitUntil: 'networkidle' })
  await page.waitForTimeout(1000)
  await page.getByText('数据库系统原理 · 期末复习', { exact: true }).first().click()
  await page.waitForTimeout(1500)

  out.beforeClick = await page.evaluate(() => ({
    msgCount: document.querySelectorAll('.msg').length,
    emptyHint: document.querySelector('.message-list__empty')?.innerText || '',
    convActive: Boolean(document.querySelector('.conversation-list__item--active')),
  }))
  await shot(page, '18b-reload-empty-chat')

  // 点历史会话
  const t0 = Date.now()
  await page.locator('.conversation-list__item').first().click()
  await page.waitForTimeout(2000)
  out.loadMs = Date.now() - t0
  out.afterClick = await page.evaluate(() => ({
    msgCount: document.querySelectorAll('.msg').length,
    text: [...document.querySelectorAll('.msg')].map((m) => m.innerText.slice(0, 200).replace(/\s+/g, ' ')),
  }))
  await page.waitForTimeout(800)
  await shot(page, '18c-history-loaded')

  // 展开来源
  const srcSummary = page.locator('.sources__summary').first()
  if (await srcSummary.count()) {
    await srcSummary.click()
    await page.waitForTimeout(500)
  }
  out.sources = await page.evaluate(() =>
    [...document.querySelectorAll('.source')].map((s) => ({
      head: s.querySelector('.source__head')?.innerText.replace(/\s+/g, ' ').trim(),
      excerpt: s.querySelector('.source__excerpt')?.innerText.replace(/\s+/g, ' ').trim(),
    })),
  )
  await shot(page, '20-sources-expanded')

  const full = page.locator('.source__full summary').first()
  if (await full.count()) {
    await full.click()
    await page.waitForTimeout(300)
    await shot(page, '21-source-full-text')
    out.fullText = await page.locator('.source__content').first().innerText()
  }

  const trace = page.locator('.msg__trace-summary').first()
  if (await trace.count()) {
    await trace.click()
    await page.waitForTimeout(400)
    out.trace = await page.evaluate(() => document.querySelector('.msg__trace-body')?.innerText || '')
    await shot(page, '22-trace-expanded')
  }

  // 会话条目是否有更多操作入口？
  out.convItemHtml = await page.locator('.conversation-list__item').first().evaluate((e) => e.outerHTML.slice(0, 800))
  out.hasSearchInput = await page.evaluate(() => Boolean(document.querySelector('input[type="search"]')))
  saveJson('05b-history-sources.json', { ...out, log })
  console.log('BEFORE CLICK', JSON.stringify(out.beforeClick))
  console.log('AFTER CLICK', JSON.stringify(out.afterClick, null, 2))
  console.log('LOAD_MS', out.loadMs)
  console.log('--- SOURCES ---')
  out.sources.forEach((s) => console.log(JSON.stringify(s)))
  console.log('--- FULL ---', (out.fullText || '').slice(0, 300))
  console.log('--- TRACE ---', out.trace)
  console.log('HAS SEARCH', out.hasSearchInput)
  console.log('CONV ITEM HTML', out.convItemHtml)
} finally {
  await browser.close()
}
