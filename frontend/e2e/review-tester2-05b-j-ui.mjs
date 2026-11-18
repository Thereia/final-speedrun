/**
 * 05b · J 的浏览器侧：篡改 localStorage token。
 * 场景 1：access 乱码 + refresh 有效 → 应自动续期并继续；
 * 场景 2：access 与 refresh 都是乱码 → 应清理并回登录页，不白屏/死循环。
 */
import {
  BASE,
  health,
  launch,
  loadJson,
  login,
  record,
  saveJson,
  shot,
  sleep,
  uiLogin,
} from './review-tester2-lib.mjs'

const state = loadJson('state.json')
const a = await login(state.userA.username, state.password)
state.userA.access_token = a.access_token
saveJson('state.json', state)

const h = await health()
if (h.status !== 200) {
  record('env', 'j-ui-health', {
    title: '环境不可用，未验证：J-UI 前 health 非 200',
    actual: `HTTP ${h.status} ${h.text ?? h.error}`,
  })
  process.exit(2)
}

const { browser, ctx, page, log } = await launch()
try {
  await uiLogin(page, state.userA.username, state.password)
  await page.getByRole('button', { name: '打开笔记本 A-对话与时间' }).click()
  await page.getByRole('button', { name: '← 返回笔记本' }).waitFor({ timeout: 15000 })

  /* 场景 1：access 乱码，refresh 有效 */
  const validRefresh = await page.evaluate(() => localStorage.getItem('refresh_token'))
  await page.evaluate(() => localStorage.setItem('access_token', 'garbage.access.token'))
  let refreshCount = 0
  let refreshStatus = 0
  const onResp = (res) => {
    if (res.url().includes('/api/auth/refresh')) {
      refreshCount += 1
      refreshStatus = res.status()
    }
  }
  page.on('response', onResp)
  await page.getByRole('button', { name: '← 返回笔记本' }).click()
  await sleep(3000)
  const tokenNow = await page.evaluate(() => localStorage.getItem('access_token'))
  const homeNow = await page.locator('button.notebooks-home__primary').first().isVisible().catch(() => false)
  const loginNow = await page.getByRole('button', { name: '登录' }).isVisible().catch(() => false)
  page.off('response', onResp)
  await shot(page, 'jui-01-garbage-access-valid-refresh')
  record(refreshCount > 0 && refreshStatus === 200 && homeNow && !loginNow ? 'ok' : 'confirmed', 'J-ui-garbage-access', {
    title: 'access_token 乱码 + refresh_token 有效，触发 axios 请求',
    expected: '自动 refresh 200，继续使用，不踢回登录页',
    actual: `refresh=${refreshCount}/${refreshStatus} tokenChanged=${tokenNow !== 'garbage.access.token'} home=${homeNow} login=${loginNow}`,
    severity: refreshCount > 0 && homeNow ? 'N/A' : '严重',
    evidence: { net: log.net.slice(-6) },
  })

  /* 场景 2：两个 token 都是乱码 */
  await page.getByRole('button', { name: '打开笔记本 A-对话与时间' }).click()
  await page.getByRole('button', { name: '← 返回笔记本' }).waitFor({ timeout: 15000 })
  await page.evaluate(() => {
    localStorage.setItem('access_token', 'garbage.access.token')
    localStorage.setItem('refresh_token', 'garbage.refresh.token')
  })
  let refresh2 = 0
  let refresh2Status = 0
  const onResp2 = (res) => {
    if (res.url().includes('/api/auth/refresh')) {
      refresh2 += 1
      refresh2Status = res.status()
    }
  }
  page.on('response', onResp2)
  await page.getByRole('button', { name: '← 返回笔记本' }).click()
  await sleep(4000)
  page.off('response', onResp2)
  const loginVisible = await page.getByRole('button', { name: '登录' }).isVisible().catch(() => false)
  const cleared = await page.evaluate(
    () => !localStorage.getItem('access_token') && !localStorage.getItem('refresh_token'),
  )
  const bodyText = (await page.locator('body').innerText().catch(() => '')).replace(/\s+/g, ' ').slice(0, 160)
  await shot(page, 'jui-02-garbage-both')
  record(loginVisible && cleared ? 'ok' : 'confirmed', 'J-ui-garbage-both', {
    title: 'access_token 与 refresh_token 都改成乱码后触发 axios 请求',
    expected: 'refresh 401 → 清理 token → 回登录页，不白屏、不无限重试',
    actual: `refresh=${refresh2}/${refresh2Status} login=${loginVisible} cleared=${cleared} body=${bodyText}`,
    severity: loginVisible ? 'N/A' : '严重',
    evidence: { validRefreshKept: Boolean(validRefresh), net: log.net.slice(-8), pageerror: log.pageerror },
  })

  record('ok', 'J-ui-console', {
    title: 'J-UI 期间控制台/网络',
    actual: `console=${JSON.stringify(log.console.slice(-10))} pageerror=${JSON.stringify(log.pageerror.slice(-10))} dialogs=${JSON.stringify(log.dialogs)}`,
  })
} catch (e) {
  record('unconfirmed', 'j-ui-exception', {
    title: 'J-UI 脚本异常',
    actual: String(e).slice(0, 500),
    evidence: { console: log.console, pageerror: log.pageerror, net: log.net.slice(-8) },
  })
  await shot(page, 'jui-99-exception').catch(() => {})
}
await browser.close()
console.log('DONE j-ui')
