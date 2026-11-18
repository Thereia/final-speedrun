/**
 * 09b · 历史「本轮流程」展开态留证：刷新后工具列表消失。
 */
import {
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
  record('env', 'hist-trace-health', {
    title: '环境不可用，未验证：历史流程留证前 health 非 200',
    actual: `HTTP ${h.status} ${h.text ?? h.error}`,
  })
  process.exit(2)
}

const { browser, page } = await launch()
try {
  await uiLogin(page, state.userA.username, state.password)
  await page.getByRole('button', { name: '打开笔记本 A-对话与时间' }).click()
  await page.getByRole('button', { name: '← 返回笔记本' }).waitFor({ timeout: 15000 })
  await sleep(1500)
  // 选择有完整回答的历史会话（标题为 T2MARK-ALPHA-2026111，3 条消息）
  const buttons = page.locator('.conversation-list__item')
  let picked = false
  for (let i = 0; i < (await buttons.count()); i += 1) {
    const text = await buttons.nth(i).innerText()
    if (text.includes('T2MARK-ALPHA-2026111') && text.includes('3 条')) {
      await buttons.nth(i).click()
      picked = true
      break
    }
  }
  await sleep(1200)
  const trace = page.locator('.msg--assistant .msg__trace').last()
  const visible = await trace.isVisible().catch(() => false)
  let summary = ''
  let stages = []
  let toolsVisible = false
  let toolsText = ''
  if (visible) {
    summary = (await trace.locator('.msg__trace-summary').innerText().catch(() => '')).trim()
    await trace.locator('summary').click()
    stages = await trace.locator('.msg__trace-stages li').allInnerTexts().catch(() => [])
    toolsVisible = await trace.locator('.msg__trace-tools').isVisible().catch(() => false)
    toolsText = (await trace.locator('.msg__trace-tools').innerText().catch(() => '')).trim()
  }
  await shot(page, 'ui-16-history-trace-expanded')
  record(visible && stages.length > 0 ? 'ok' : 'confirmed', 'D-history-trace-expanded', {
    title: '历史会话展开「本轮流程」：阶段在、工具列表缺失',
    expected: '阶段与工具都应从历史恢复（新消息时有「用到工具：…」）',
    actual: `picked=${picked} summary=${JSON.stringify(summary)} stages=${JSON.stringify(stages)} toolsVisible=${toolsVisible} toolsText=${JSON.stringify(toolsText)}`,
    severity: toolsVisible ? 'N/A' : '轻微',
    evidence: { summary, stages, toolsVisible, toolsText },
  })
} catch (e) {
  record('unconfirmed', 'hist-trace-exception', {
    title: '历史流程留证脚本异常',
    actual: String(e).slice(0, 400),
  })
  await shot(page, 'ui-17-history-trace-error').catch(() => {})
}
await browser.close()
console.log('DONE history trace shot')
