/** 等一次完整回答，截图看真实渲染效果（LaTeX、markdown、排版）。 */
import { chromium } from 'playwright'
import { join } from 'node:path'

const BASE = 'http://localhost:5173'
const USER = process.env.U || 'ui782145'
const PASS = 'Test12345'

const main = async () => {
  const b = await chromium.launch()
  const ctx = await b.newContext({ viewport: { width: 1440, height: 900 } })
  const p = await ctx.newPage()
  p.on('pageerror', (e) => console.log('PAGEERROR', e.message.slice(0, 150)))

  await p.goto(BASE, { waitUntil: 'networkidle' })
  await p.locator('input[type=text]').fill(USER)
  await p.locator('input[type=password]').fill(PASS)
  await p.locator('.login__submit').click()
  await p.waitForTimeout(3000)

  // 勾选全部文档
  const boxes = p.locator('input[type=checkbox]')
  if ((await boxes.count()) > 0) await boxes.first().check()

  await p.locator('textarea').fill('时间片轮转的最坏响应时间怎么算？按讲义内容回答，要有公式和例子。')
  await p.locator('.input-bar__send').click()
  console.log('已发送，等 90 秒…')

  for (let i = 1; i <= 9; i++) {
    await p.waitForTimeout(10000)
    const t = await p.innerText('body')
    const thinking = t.includes('思考中')
    console.log(`  ${i * 10}s  ${thinking ? '思考中…' : '已完成'}`)
    if (!thinking) break
  }

  await p.screenshot({ path: join('shots', '10-full-answer.png') })
  console.log('截图 shots/10-full-answer.png')

  // 抓回答气泡里的原始文本，看有没有未渲染的 LaTeX
  const bubbles = await p.evaluate(() => {
    const els = [...document.querySelectorAll('[class*="message"], [class*="bubble"], [class*="markdown"]')]
    return els.slice(-3).map((e) => (e.innerText || '').slice(0, 1200))
  })
  console.log('\n--- 最后一个消息气泡的文本 ---')
  bubbles.forEach((t, i) => console.log(`[${i}] ${t.slice(0, 800)}`))

  // 检查是否有 KaTeX 渲染产生的节点
  const katex = await p.evaluate(() => document.querySelectorAll('.katex, .math, mjx-container').length)
  console.log('\nKaTeX/MathJax 渲染节点数:', katex)

  await b.close()
}

main().catch((e) => {
  console.error('失败:', e.message)
  process.exit(1)
})
