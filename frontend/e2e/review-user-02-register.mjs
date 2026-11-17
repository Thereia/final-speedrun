import { launch, shot, visibleSnapshot, saveJson, STATE, report } from './review-user-lib.mjs'

/**
 * 阶段 2：注册。关注——
 *   - 注册表单要填什么、有没有告诉我校验规则
 *   - 故意先填一个弱密码，看它给什么提示（普通用户第一次就是会乱填）
 *   - 注册成功后落到哪个界面
 */
const BASE = 'http://localhost:5173/'
const { browser, ctx, page, log } = await launch()
const notes = {}

await page.goto(BASE, { waitUntil: 'domcontentloaded' })
await page.waitForTimeout(500)

// 先切到「注册」tab
await page.getByRole('tab', { name: '注册' }).click()
await page.waitForTimeout(400)
notes.registerForm = await visibleSnapshot(page)
await shot(page, '10-register-form')
report('=== 注册表单输入框 ===')
report(JSON.stringify(notes.registerForm.inputs, null, 2))
report('=== 注册表单正文 ===')
report(notes.registerForm.bodyText)

const userInput = page.locator('input[type="text"]').first()
const passInput = page.locator('input[type="password"]').first()
const submit = page.locator('button[type="submit"]')

// 故意用弱密码，看它是否说清规则
await userInput.fill('u' + Date.now().toString().slice(-9))
await passInput.fill('123')
await submit.click()
await page.waitForTimeout(1500)
await shot(page, '11-register-weak-password')
notes.weakPasswordFeedback = await page.evaluate(() => document.body.innerText.slice(0, 1500))
report('\n=== 弱密码提交后页面文字 ===')
report(notes.weakPasswordFeedback)

// 再试一个「用户名重复」/「密码刚好多一位」的边界？先正式注册
const username = 'fresh' + Date.now().toString().slice(-8)
const password = 'Review#2026a'
notes.account = { username, password }
await userInput.fill(username)
await passInput.fill(password)
await shot(page, '12-register-filled')
const tSubmit = Date.now()
await submit.click()

// 等界面变化：要么报错弹提示，要么进主界面
await page.waitForFunction(() => !document.querySelector('.login__form') || document.querySelector('.login__error'), { timeout: 25000 }).catch(() => null)
notes.registerRoundTripMs = Date.now() - tSubmit
await page.waitForTimeout(2000)
await shot(page, '13-after-register')
await shot(page, '14-after-register-full', { fullPage: true })
notes.afterRegister = await visibleSnapshot(page)
report('\n=== 注册后落在哪里 ===')
report(`URL: ${notes.afterRegister.url}  (submit→变化 ${notes.registerRoundTripMs} ms)`)
report('--- 正文 ---')
report(notes.afterRegister.bodyText)
report('--- 按钮 ---')
report(JSON.stringify(notes.afterRegister.buttons, null, 2))
report('--- 输入框 ---')
report(JSON.stringify(notes.afterRegister.inputs, null, 2))

await ctx.storageState({ path: STATE })
notes.console = log.console
notes.pageerror = log.pageerror
notes.requests = log.requests
saveJson('02-register.json', notes)
report('\n=== 控制台 ===')
report(JSON.stringify({ c: log.console, e: log.pageerror, r: log.requests }, null, 2))

await browser.close()
