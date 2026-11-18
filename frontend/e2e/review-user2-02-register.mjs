import { launch, shot, snapshot, saveJson, STATE, USER, PASS, logEvent } from './review-user2-lib.mjs'

/**
 * 第二步：注册。刻意先做两次「用户会犯的错」，看报错是否可理解：
 *  1) 空提交  2) 密码 6 位
 * 再正常注册并保存登录态。
 */
const { browser, ctx, page, log } = await launch()
const out = {}
try {
  await page.goto('http://localhost:5173/', { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(800)
  await page.getByRole('tab', { name: '注册' }).click()
  await page.waitForTimeout(300)
  await shot(page, '02-register-empty')

  // 1) 空提交
  await page.locator('button[type="submit"]').click()
  await page.waitForTimeout(500)
  const emptySubmit = await page.evaluate(() => ({
    body: document.body.innerText.slice(0, 500),
    focused: document.activeElement?.tagName + ':' + (document.activeElement?.getAttribute('placeholder') || ''),
    invalid: [...document.querySelectorAll('input')].map((i) => `${i.getAttribute('placeholder')} valid=${i.validity.valid} msg=${i.validationMessage}`),
  }))
  out.emptySubmit = emptySubmit
  await shot(page, '02b-register-empty-submit')
  console.log('EMPTY SUBMIT', JSON.stringify(emptySubmit, null, 2))

  // 2) 密码太短
  await page.locator('input[type="text"]').first().fill(USER)
  await page.locator('input[type="password"]').first().fill('123456')
  await page.locator('button[type="submit"]').click()
  await page.waitForTimeout(1500)
  out.shortPass = await page.evaluate(() => document.body.innerText.slice(0, 800))
  await shot(page, '02c-register-short-password')
  console.log('SHORT PASS', out.shortPass)

  // 3) 正常注册
  await page.locator('input[type="password"]').first().fill(PASS)
  const t0 = Date.now()
  await page.locator('button[type="submit"]').click()
  await page.waitForFunction(() => !document.querySelector('.login__form'), { timeout: 20000 }).catch(() => {})
  out.registerMs = Date.now() - t0
  await page.waitForTimeout(1200)
  await ctx.storageState({ path: STATE })
  out.afterRegister = await snapshot(page)
  await shot(page, '03-home-after-register')
  saveJson('02-register.json', { ...out, log })
  console.log('REGISTER_MS', out.registerMs)
  console.log('--- HOME TEXT ---')
  console.log(out.afterRegister.bodyText)
  console.log('--- BUTTONS ---')
  console.log(out.afterRegister.buttons.join('\n'))
  console.log('--- INPUTS ---')
  console.log(out.afterRegister.inputs.join('\n'))
  console.log('console', log.console)
  logEvent('register', { ok: true, ms: out.registerMs })
} finally {
  await browser.close()
}
