import { launch, saveJson, STATE, report, shot } from './review-user-lib.mjs'
import { ask } from './review-user-ask.mjs'

/**
 * 阶段 8：追问。
 * 上一轮回答声称「材料未给出」，但它自己的参考来源里就有实验三的评分。
 * 于是像普通用户一样直接质问：你来源里明明有，为什么说没有？请按来源回答。
 * 观察：会不会承认 + 按材料回答；顺带看多轮上下文是否还在。
 */
const BASE = 'http://localhost:5173/'
const QUESTION =
  '你下面的「参考来源」里明明写着「实验三考核与提交要求：占总评 15%，报告 40 分……迟交每天扣 5 分、最多扣 20 分」，为什么上面说材料里没有？请直接按来源里的原文回答我：评分构成和迟交规则到底是什么。'
const { browser, ctx, page, log } = await launch({ storageState: STATE })

await page.goto(BASE, { waitUntil: 'domcontentloaded' })
await page.waitForTimeout(1800)
const inWs = (await page.locator('.input-bar textarea, textarea').count()) > 0
if (!inWs) {
  await page.getByText('数据库事务复习').first().click()
  await page.waitForTimeout(1200)
}
// 刷新后是否自动回到上次那段会话
const priorVisible = await page.evaluate(() => document.body.innerText.includes('实验三的评分是怎么构成的'))
report(`刷新后上一轮对话是否还在页面上：${priorVisible}`)
await shot(page, '60-before-followup')

const r = await ask(page, QUESTION, { prefix: '61-followup', maxWaitMs: 240000 })
await shot(page, '62-followup-full', { fullPage: true })

report('=== 追问结果 ===')
report(`首字：${r.firstToken ?? '无'} s　结束：${JSON.stringify(r.terminal)}`)
report('--- 时间线（只打阶段变化）---')
let lastStage = null
for (const e of r.timeline) {
  if (e.stage !== lastStage) {
    report(`t=${e.t}s stage=${e.stage ?? '-'} waiting=${e.waiting} len=${e.len}`)
    lastStage = e.stage
  }
}
report('\n--- 追问回答全文 ---')
report(r.final.lastAssistantText)
report('\n--- 页面上共有几条回答 ---')
report(String(r.final.assistantCount))

saveJson('08-followup.json', { ...r, console: log.console, pageerror: log.pageerror, requests: log.requests })
await ctx.storageState({ path: STATE })
report('\n=== 控制台 ===')
report(JSON.stringify({ c: log.console.slice(0, 6), e: log.pageerror, r: log.requests.slice(0, 6) }, null, 2))
await browser.close()
