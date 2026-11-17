import { launch, shot, report, STATE } from './review-user-lib.mjs'

const { browser, page, log } = await launch({ storageState: STATE })
await page.goto('http://localhost:5173/', { waitUntil: 'domcontentloaded' })
await page.waitForTimeout(3000)
report('URL:', page.url())
report('--- body ---')
report(await page.evaluate(() => document.body.innerText.slice(0, 1500)))
report('--- html head ---')
report(await page.evaluate(() => document.querySelector('main, .app, #app')?.outerHTML?.slice(0, 1200) ?? 'no root'))
report('--- console ---')
report(JSON.stringify(log, null, 2).slice(0, 2000))
await shot(page, '69-probe-current')
await browser.close()
