/** 验证消息时间与「本轮流程」的实际渲染（复用 t10 假后端 + 注入 localStorage 跳过登录） */
import { chromium } from 'playwright'

const BASE = process.env.BASE || 'http://localhost:4186'
const b = await chromium.launch()
const ctx = await b.newContext({ viewport: { width: 1440, height: 900 } })
const p = await ctx.newPage()
p.on('pageerror', (e) => console.log('PAGEERROR', e.message.slice(0, 150)))
await p.addInitScript(() => {
  localStorage.setItem('access_token', 'fake-token')
  localStorage.setItem('username', 'alice')
})

await p.goto(BASE, { waitUntil: 'networkidle' })
await p.locator('[aria-label="打开笔记本 操作系统复习"]').click()
await p.waitForSelector('.workspace')
await p.waitForTimeout(600)

await p.locator('textarea').fill('时间片轮转最坏响应时间怎么算？')
await p.locator('.input-bar__send').click()
await p.waitForTimeout(6000)

const c = await p.evaluate(() => ({
  times: document.querySelectorAll('.msg__time').length,
  traces: document.querySelectorAll('.msg__trace').length,
  firstTime: document.querySelector('.msg__time')?.textContent?.trim() ?? null,
  traceText: document.querySelector('.msg__trace')?.textContent?.replace(/\s+/g, ' ').trim() ?? null,
}))
console.log('时间元素:', c.times, '| 流程框:', c.traces)
console.log('首个时间:', c.firstTime)
console.log('流程框:', c.traceText)

if (c.traces > 0) {
  await p.locator('.msg__trace summary').first().click()
  await p.waitForTimeout(300)
  console.log('展开后:', await p.evaluate(() =>
    document.querySelector('.msg__trace-body')?.textContent?.replace(/\s+/g, ' ').trim() ?? null))
}

await p.screenshot({ path: 'shots/44-msg-meta.png' })
console.log('截图 shots/44-msg-meta.png')
await b.close()
