/**
 * 普通用户视角完整走查：注册 → 登录 → 上传 → 勾选 → 提问 → 刷新 → 找登出
 * 每步截图到 shots/，收集控制台错误与网络失败。
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'

const OUT = 'shots'
const BASE = process.env.BASE_URL || 'http://localhost:5173'
const USER = `ui${Date.now().toString().slice(-6)}`
const PASS = 'Test12345'
const DOC = 'E:/code/final-speedrun/backend/tests/fixtures/os-ch3-scheduling.docx'
mkdirSync(OUT, { recursive: true })

const say = (s) => console.log(s)

const main = async () => {
  const browser = await chromium.launch()
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } })
  const page = await ctx.newPage()
  const errs = []
  page.on('console', (m) => m.type() === 'error' && errs.push(m.text().slice(0, 200)))
  page.on('pageerror', (e) => errs.push('PAGEERROR ' + e.message.slice(0, 200)))
  page.on('requestfailed', (r) => errs.push(`REQFAIL ${r.url().slice(-50)} ${r.failure()?.errorText}`))

  const shot = async (n) => {
    await page.screenshot({ path: join(OUT, `${n}.png`) })
    say(`  [截图] ${n}.png`)
  }
  const text = async () => (await page.innerText('body')).replace(/\n+/g, ' | ')

  say('\n===== 1. 注册 =====')
  await page.goto(BASE, { waitUntil: 'networkidle' })
  await page.getByRole('tab', { name: '注册' }).click()
  await page.locator('input[type=text]').fill(USER)
  await page.locator('input[type=password]').fill(PASS)
  await shot('02-register')
  await page.locator('button[type=submit]').click()
  await page.waitForTimeout(3000)
  say('  提交后: ' + (await text()).slice(0, 150))
  await shot('03-after-register-submit')

  say('\n===== 2. 登录 =====')
  if ((await text()).includes('用户名')) {
    await page.getByRole('tab', { name: '登录' }).click()
    await page.locator('input[type=text]').fill(USER)
    await page.locator('input[type=password]').fill(PASS)
    await page.locator('button[type=submit]').click()
    await page.waitForTimeout(3000)
  }
  say('  登录后: ' + (await text()).slice(0, 300))
  await shot('04-home-empty')

  say('\n===== 3. 上传文档 =====')
  const before = await text()
  const hasUploadBtn = before.includes('上传')
  say('  文案里有"上传": ' + hasUploadBtn)

  // 上传入口通常是隐藏的 input[type=file]
  const fileInput = page.locator('input[type=file]')
  const fileCount = await fileInput.count()
  say(`  发现 ${fileCount} 个 file input`)
  if (fileCount > 0) {
    await fileInput.first().setInputFiles(DOC)
    say('  已塞入文件，等待解析+向量化…')
    await page.waitForTimeout(15000)
    await shot('05-after-upload')
    say('  上传后: ' + (await text()).slice(0, 400))
  }

  say('\n===== 4. 勾选文档 =====')
  const checkboxes = page.locator('input[type=checkbox]')
  say(`  发现 ${await checkboxes.count()} 个 checkbox`)
  if ((await checkboxes.count()) > 0) {
    await checkboxes.first().check()
    await page.waitForTimeout(500)
    await shot('06-selected')
    say('  勾选后: ' + (await text()).slice(0, 400))
  }

  say('\n===== 5. 提问 =====')
  const ta = page.locator('textarea')
  const taCount = await ta.count()
  say(`  找到 ${taCount} 个 textarea`)
  if (taCount > 0) {
    await ta.first().fill('时间片轮转的最坏响应时间怎么算？按讲义内容回答。')
    await shot('07-typed')
    await page.keyboard.press('Enter')
    say('  已发送，等待 Agent（含 embedding + LLM，可能要 30s+）')
    await page.waitForTimeout(45000)
    await shot('08-answer')
    say('  回答后: ' + (await text()).slice(0, 600))
  }

  say('\n===== 6. 刷新页面（测会话保持）=====')
  await page.reload({ waitUntil: 'networkidle' })
  await page.waitForTimeout(3000)
  const afterReload = await text()
  say('  刷新后: ' + afterReload.slice(0, 400))
  say('  刷新后还在登录态? ' + !afterReload.includes('密码'))
  say('  刷新后对话还在? ' + afterReload.includes('时间片'))
  await shot('09-after-reload')

  say('\n===== 7. 找登出入口 =====')
  const allBtns = await page.evaluate(() =>
    [...document.querySelectorAll('button')].map((b) => (b.innerText || '').trim()).filter(Boolean)
  )
  say('  页面上所有按钮: ' + JSON.stringify(allBtns))
  say('  有登出按钮? ' + allBtns.some((t) => t.includes('登出') || t.includes('退出')))

  say('\n===== 控制台/网络错误 =====')
  say(errs.length ? errs.slice(0, 15).join('\n') : '  无')
  say(`\n测试账号: ${USER} / ${PASS}`)
  await browser.close()
}

main().catch((e) => {
  console.error('脚本失败:', e.message)
  process.exit(1)
})
