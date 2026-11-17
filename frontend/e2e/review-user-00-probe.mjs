import { launch, shot, report } from './review-user-lib.mjs'

const { browser, page } = await launch()
await page.goto('http://localhost:5173/', { waitUntil: 'domcontentloaded' })
await page.waitForTimeout(800)
const html = await page.evaluate(() => {
  const card = document.querySelector('form') || document.body
  const clickable = [...document.querySelectorAll('button,[role="button"],[role="tab"],a,[class*="tab"]')].map((e) => ({
    tag: e.tagName.toLowerCase(),
    cls: typeof e.className === 'string' ? e.className : null,
    role: e.getAttribute('role'),
    type: e.getAttribute('type'),
    text: (e.innerText || '').trim().slice(0, 30),
  }))
  return { clickable, formHtml: (document.querySelector('form')?.outerHTML || '').slice(0, 2500) }
})
report(JSON.stringify(html, null, 2))
await shot(page, '09-dom-probe')
await browser.close()
