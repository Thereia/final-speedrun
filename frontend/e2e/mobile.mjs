import { chromium } from 'playwright'
const b = await chromium.launch()
const ctx = await b.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2 })
const p = await ctx.newPage()
await p.goto('http://localhost:5173', { waitUntil: 'networkidle' })
await p.waitForTimeout(1500)
await p.screenshot({ path: 'shots/11-mobile-login.png' })
await p.locator('input[type=text]').fill(process.env.U || 'ui782145')
await p.locator('input[type=password]').fill('Test12345')
await p.locator('.login__submit').click()
await p.waitForTimeout(3000)
await p.screenshot({ path: 'shots/12-mobile-home.png' })
const overflow = await p.evaluate(() => ({
  scrollW: document.documentElement.scrollWidth,
  clientW: document.documentElement.clientWidth,
}))
console.log('移动端横向溢出:', overflow, overflow.scrollW > overflow.clientW ? '← 有横向滚动条' : 'OK')
await b.close()
