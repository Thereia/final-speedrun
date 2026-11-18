import { launch, shot } from './review-user2-lib.mjs'

/** 移动端 390×844：未登录首屏。后端在 15:45 后无响应，暂时只能拍到这一屏。 */
const { browser, ctx, page, log } = await launch({ viewport: { width: 390, height: 844 }, hasTouch: true })
try {
  await page.goto('http://localhost:5173/', { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(1500)
  await shot(page, '28-mobile-login')
  const m = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    innerWidth,
    body: document.body.innerText.slice(0, 400),
    cardWidth: document.querySelector('.login__card')?.getBoundingClientRect().width,
  }))
  console.log(JSON.stringify(m, null, 2))
} finally {
  await browser.close()
}
