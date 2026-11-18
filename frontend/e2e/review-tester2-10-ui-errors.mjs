/**
 * 10 · 把两个已确认的接口失败在 UI 上留证：
 * - 5 万字符 → 对话错误条原文
 * - 随机字节 .docx → 上传失败提示原文
 */
import path from 'node:path'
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
  record('env', 'ui-error-health', {
    title: '环境不可用，未验证：UI 错误呈现前 health 非 200',
    actual: `HTTP ${h.status} ${h.text ?? h.error}`,
  })
  process.exit(2)
}

const { browser, page, log } = await launch()
try {
  await uiLogin(page, state.userA.username, state.password)

  // 5 万字符
  await page.getByRole('button', { name: '打开笔记本 A-输入渲染' }).click()
  await page.getByRole('button', { name: '← 返回笔记本' }).waitFor({ timeout: 15000 })
  await page.getByRole('button', { name: '新对话' }).first().click()
  await page.getByLabel('消息输入框').fill('测'.repeat(50000))
  await page.getByRole('button', { name: '发送' }).click()
  await page.locator('.chat-box__error').waitFor({ timeout: 30000 }).catch(() => {})
  const errorText = (await page.locator('.chat-box__error').innerText().catch(() => '')).trim()
  const errorVisible = await page.locator('.chat-box__error').isVisible().catch(() => false)
  await shot(page, 'ui-50k-error')
  record(errorVisible ? 'confirmed' : 'unconfirmed', 'I-50k-ui-error', {
    title: '5 万字符提问时界面显示的错误文案',
    expected: '可读的输入上限提示（如「问题过长，请缩短」）',
    actual: `visible=${errorVisible} text=${JSON.stringify(errorText.slice(0, 300))}`,
    severity: '一般',
    evidence: { errorText },
  })

  // 随机字节 .docx 上传
  await page.getByRole('button', { name: '← 返回笔记本' }).click()
  await sleep(800)
  await page.getByRole('button', { name: '打开笔记本 A-上传边界' }).click()
  await page.getByRole('button', { name: '← 返回笔记本' }).waitFor({ timeout: 15000 })
  await page.locator('.file-panel__input').setInputFiles(path.resolve('e2e', '_review-tester2-fixtures', 'random.docx'))
  await page.locator('.file-panel__feedback').waitFor({ timeout: 30000 }).catch(() => {})
  const upFeedback = (await page.locator('.file-panel__feedback').innerText().catch(() => '')).trim()
  await shot(page, 'ui-random-docx-error')
  record(upFeedback.includes('500') ? 'confirmed' : 'unconfirmed', 'H-random-docx-ui-error', {
    title: '随机字节 .docx 上传时界面显示的错误',
    expected: '可读的「文档损坏/无法解析」提示',
    actual: `feedback=${JSON.stringify(upFeedback)}`,
    severity: '一般',
  })

  record('ok', 'ui-error-console', {
    title: '错误呈现期间控制台',
    actual: `console=${JSON.stringify(log.console.slice(-6))} pageerror=${JSON.stringify(log.pageerror.slice(-6))}`,
  })
} catch (e) {
  const hh = await health()
  record(hh.status === 200 ? 'unconfirmed' : 'env', 'ui-error-exception', {
    title: '错误呈现脚本异常',
    actual: String(e).slice(0, 500),
    evidence: { console: log.console.slice(-8), pageerror: log.pageerror.slice(-8) },
  })
  await shot(page, 'ui-error-99').catch(() => {})
}
await browser.close()
console.log('DONE ui errors')
