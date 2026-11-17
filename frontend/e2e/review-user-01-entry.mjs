import { launch, timer, shot, visibleSnapshot, saveJson, BASE, report } from './review-user-lib.mjs'

/**
 * 阶段 1：以「只知道网址」的新用户身份打开首页。
 * 目标：记录首屏 3 秒内看到什么、有多少可辨认的入口、有没有注册入口。
 * Python: python e2e/review-user-01-entry.mjs   ← 用 node 跑
 */
const T = timer()
const { browser, ctx, page, log } = await launch()
const marks = {}

await page.goto(BASE, { waitUntil: 'domcontentloaded' })
marks.domContentLoaded = T.elapsed()

// 首屏三秒：每 300ms 截一次，看用户到底什么时候能看懂这是啥
await page.waitForTimeout(300)
marks.at300ms = T.elapsed()
await shot(page, '01-entry-0300ms')

await page.waitForTimeout(700)
marks.at1000ms = T.elapsed()
await shot(page, '02-entry-1000ms')

await page.waitForTimeout(2000)
marks.at3000ms = T.elapsed()
await shot(page, '03-entry-3000ms')
marks.threeSecond = await visibleSnapshot(page)

// 等网络彻底安静，看最终首屏
try {
  await page.waitForLoadState('networkidle', { timeout: 15000 })
} catch {
  marks.networkidleTimeout = true
}
marks.networkIdle = T.elapsed()
await shot(page, '04-entry-networkidle')
await shot(page, '05-entry-networkidle-full', { fullPage: true })
marks.final = await visibleSnapshot(page)

// 3 秒时和网络空闲时的可见文字（标题 + 正文）有多大差异
saveJson('01-entry.json', {
  marks,
  console: log.console,
  pageerror: log.pageerror,
  requests: log.requests,
})

report('=== 计时 ===')
report(JSON.stringify(marks.networkIdle !== undefined ? { ...marks, final: undefined, threeSecond: undefined } : marks, null, 2))
report('\n=== 3 秒时可见的标题 ===')
report(JSON.stringify(marks.threeSecond.headings, null, 2))
report('\n=== 3 秒时可见的按钮 ===')
report(JSON.stringify(marks.threeSecond.buttons, null, 2))
report('\n=== 3 秒时可见输入框 ===')
report(JSON.stringify(marks.threeSecond.inputs, null, 2))
report('\n=== 最终页面正文 ===')
report(marks.final.bodyText)
report('\n=== 控制台错误 / 失败请求 ===')
report(JSON.stringify({ console: log.console, pageerror: log.pageerror, requests: log.requests }, null, 2))

await browser.close()
