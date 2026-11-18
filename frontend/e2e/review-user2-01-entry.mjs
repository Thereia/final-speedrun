import { launch, shot, snapshot, saveJson, BASE } from './review-user2-lib.mjs'

/**
 * 第一步：完全陌生地打开站点。不登录、不看文档。
 * 记录第一屏看到什么、要花多久才明白「这网站干什么、我下一步该做什么」。
 */
const t = Date.now()
const { browser, ctx, page, log } = await launch()
const timings = {}
try {
  const nav = Date.now()
  await page.goto(BASE, { waitUntil: 'domcontentloaded' })
  timings.domContentLoaded = Date.now() - nav
  await page.waitForTimeout(1200)
  timings.settled = Date.now() - nav

  const snap = await snapshot(page)
  await shot(page, '01-entry-1440')
  saveJson('01-entry.json', { timings, snap, log })
  console.log('URL', snap.url)
  console.log('TITLE', snap.title)
  console.log('--- visible text ---')
  console.log(snap.bodyText)
  console.log('--- buttons ---')
  console.log(snap.buttons.join('\n'))
  console.log('--- inputs ---')
  console.log(snap.inputs.join('\n'))
  console.log('--- font sizes ---', snap.fontSizes.join(', '))
  console.log('timings', timings)
  console.log('console errors', log.console.slice(0, 10))
} finally {
  await browser.close()
}
console.log('TOTAL_MS', Date.now() - t)
