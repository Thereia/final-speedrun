import { launch, shot, STATE } from './review-user2-lib.mjs'

const { browser, ctx, page, log } = await launch({ storageState: STATE })
try {
  await page.goto('http://localhost:5173/', { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(4000)
  await shot(page, 'probe-state')
  const st = await page.evaluate(() => ({
    url: location.href,
    body: document.body.innerText.slice(0, 800),
    ls: Object.fromEntries(Object.entries(localStorage).map(([k, v]) => [k, String(v).slice(0, 40)])),
  }))
  console.log(JSON.stringify(st, null, 2))
  console.log(log.api.slice(-10))
} finally {
  await browser.close()
}
