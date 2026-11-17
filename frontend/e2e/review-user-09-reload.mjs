import { launch, saveJson, STATE, report, shot, visibleSnapshot, login, openNotebook } from './review-user-lib.mjs'

/**
 * 阶段 9：登录态与刷新。
 * 上一轮结束时页面已经被弹回登录页（access token 15 分钟过期，前端没自动续期），
 * 所以这里先用账号登录，再看：刷新后对话还在不在、点「新对话」再切回来能不能找回。
 */
const BASE = 'http://localhost:5173/'
const USER = 'fresh25457752'
const PASS = 'Review#2026a'
const { browser, ctx, page, log } = await launch({ storageState: STATE })
const out = {}

await page.goto(BASE, { waitUntil: 'domcontentloaded' })
await page.waitForTimeout(1500)
out.wasLoggedOut = await page.evaluate(() => !!document.querySelector('.login__form'))
await shot(page, '69-token-expired-login')
if (out.wasLoggedOut) out.loginMs = await login(page, USER, PASS)
await page.waitForTimeout(1200)
await shot(page, '70-after-login')

const opened = await openNotebook(page, '数据库事务复习')
out.openedNotebook = opened
await page.waitForTimeout(1200)

const readChat = () =>
  page.evaluate(() => ({
    userMsgs: [...document.querySelectorAll('.msg--user')].map((e) => e.innerText.trim().slice(0, 60)),
    assistantCount: document.querySelectorAll('.msg--assistant').length,
    lastAssistantTail: [...document.querySelectorAll('.msg--assistant')].pop()?.innerText.trim().slice(-150) ?? null,
    conversationItems: [...document.querySelectorAll('[class*="conversation-list"] button, [class*="conversation"] li')].map((e) => e.innerText.replace(/\s+/g, ' ').trim().slice(0, 70)).filter(Boolean).slice(0, 8),
    sidebarText: document.querySelector('[class*="conversation-list"]')?.innerText?.replace(/\n/g, ' | ').slice(0, 400) ?? null,
  }))

// 刷新之前：确保页面上是上一段会话
out.beforeReload = await readChat()
await shot(page, '71-before-reload')

const t0 = Date.now()
await page.reload({ waitUntil: 'domcontentloaded' })
await page.waitForTimeout(3000)
out.reloadMs = Date.now() - t0
await shot(page, '72-after-reload')
out.afterReload = await readChat()
out.afterReloadUrl = page.url()
out.afterReloadBody = await page.evaluate(() => document.body.innerText.slice(0, 900))

report('=== 登录与刷新 ===')
report(`打开首页时已经是登出状态：${out.wasLoggedOut}（登录耗时 ${out.loginMs ?? '-'} ms）`)
report(`自动进入笔记本：${out.openedNotebook}`)
report(`刷新前：用户消息 ${JSON.stringify(out.beforeReload.userMsgs)}；回答 ${out.beforeReload.assistantCount} 条`)
report(`刷新耗时 ${out.reloadMs} ms，URL ${out.afterReloadUrl}`)
report(`刷新后：用户消息 ${JSON.stringify(out.afterReload.userMsgs)}；回答 ${out.afterReload.assistantCount} 条`)
report(`刷新后页面尾部：${out.afterReload.lastAssistantTail ?? '-'}`)
report(`会话列表：${out.afterReload.sidebarText ?? '-'}`)
report('--- 刷新后页面正文 ---')
report(out.afterReloadBody)

// 新对话 → 切回旧会话
const newBtn = page.getByRole('button', { name: '新对话' }).first()
if (await newBtn.count()) {
  await newBtn.click()
  await page.waitForTimeout(1500)
  await shot(page, '73-new-conversation')
  out.afterNewConversation = await readChat()
  report('\n=== 点「新对话」后 ===')
  report(JSON.stringify(out.afterNewConversation, null, 2))

  const item = page.locator('[class*="conversation-list__item"], [class*="conversation-item"]').first()
  if (await item.count()) {
    await item.click()
    await page.waitForTimeout(2500)
    await shot(page, '74-back-to-conversation')
    out.afterSwitchBack = await readChat()
    report('\n=== 切回旧会话 ===')
    report(JSON.stringify(out.afterSwitchBack, null, 2))
  } else {
    report('\n左侧会话列表没有可点的条目')
  }
}

out.snapshot = await visibleSnapshot(page)
out.console = log.console
out.requests = log.requests
saveJson('09-reload.json', out)
await ctx.storageState({ path: STATE })
await browser.close()
