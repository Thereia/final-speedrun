import { launch, saveJson, STATE, report, shot } from './review-user-lib.mjs'
import { ask } from './review-user-ask.mjs'

/**
 * 阶段 7：重发第一次提问（上次因服务端 500 中断，界面提示「可重新发送重试」）。
 * 用同一句问题，记录真实的首字延迟、总耗时、回答是否用上了文件里的具体数字。
 */
const BASE = 'http://localhost:5173/'
const QUESTION = '实验三的评分是怎么构成的？迟交怎么扣分？'
const { browser, ctx, page, log } = await launch({ storageState: STATE })

await page.goto(BASE, { waitUntil: 'domcontentloaded' })
await page.waitForTimeout(1800)
const inWorkspace = (await page.locator('.input-bar textarea, textarea').count()) > 0
if (!inWorkspace) {
  await page.getByText('数据库事务复习').first().click()
  await page.waitForTimeout(1200)
}
await shot(page, '55-retry-before-send')

const r = await ask(page, QUESTION, { prefix: '56-retry', maxWaitMs: 240000 })
await shot(page, '57-retry-done-full', { fullPage: true })

report('=== 重发结果 ===')
report(`首字（回答正文出现）：${r.firstToken ?? '无'} s`)
report(`结束：${JSON.stringify(r.terminal)}`)
report('--- 时间线 ---')
for (const e of r.timeline) report(`t=${e.t}s stage=${e.stage ?? '-'} waiting=${e.waiting} len=${e.len} err=${e.errorBanner ?? '-'} | ${e.tail.slice(0, 110)}`)
report('\n--- 回答全文 ---')
report(r.final.lastAssistantText)
report('\n--- 来源区 ---')
report(JSON.stringify(r.final.sources, null, 2))
report('\n--- 页面尾部 ---')
report(r.final.body.slice(-800))

const out = { ...r, console: log.console, pageerror: log.pageerror, requests: log.requests }
saveJson('07-retry-answer.json', out)
await ctx.storageState({ path: STATE })
report('\n=== 控制台 ===')
report(JSON.stringify({ c: log.console.slice(0, 8), e: log.pageerror, r: log.requests.slice(0, 8) }, null, 2))
await browser.close()
