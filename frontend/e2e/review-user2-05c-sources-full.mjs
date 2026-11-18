import { launch, shot, saveJson, STATE } from './review-user2-lib.mjs'

/** 第五步（c）：把 5 个检索片段的完整正文都展开，确认「考试范围」那段原文到底有没有被检索到。 */
const { browser, ctx, page, log } = await launch({ storageState: STATE })
const out = { sources: [] }
try {
  await page.goto('http://localhost:5173/', { waitUntil: 'networkidle' })
  await page.waitForTimeout(1000)
  await page.getByText('数据库系统原理 · 期末复习', { exact: true }).first().click()
  await page.waitForTimeout(1200)
  await page.locator('.conversation-list__item').first().click()
  await page.waitForTimeout(1800)
  await page.locator('.sources__summary').first().click()
  await page.waitForTimeout(400)
  const n = await page.locator('.source').count()
  for (let i = 0; i < n; i++) {
    const item = page.locator('.source').nth(i)
    const head = (await item.locator('.source__head').innerText()).replace(/\s+/g, ' ')
    const excerpt = (await item.locator('.source__excerpt').innerText()).replace(/\s+/g, ' ')
    const fs = item.locator('.source__full summary')
    if (await fs.count()) {
      await fs.click()
      await page.waitForTimeout(200)
    }
    const full = (await item.locator('.source__content').innerText()).replace(/\s+/g, ' ')
    out.sources.push({ head, excerpt, full })
  }
  await shot(page, '21b-all-sources-full')
  saveJson('05c-sources-full.json', { ...out, log })
  out.sources.forEach((s, i) => {
    console.log(`--- [${i}] ${s.head} ---`)
    console.log('EXCERPT:', s.excerpt)
    console.log('FULL:', s.full.slice(0, 600))
    console.log('包含考试范围?', /考试范围|题型|不考|第 6 章/.test(s.full))
  })
} finally {
  await browser.close()
}
