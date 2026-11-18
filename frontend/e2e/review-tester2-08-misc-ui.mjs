/**
 * 08 · 补充 UI 场景：
 * - B 的「复用已有内容」提示（UI 文案）
 * - G 的「没答完再发一条」
 * - I 的文件名 HTML 渲染（第三个可能被当标签渲染的位置）
 */
import fs from 'node:fs'
import path from 'node:path'
import {
  BASE,
  getNotebook,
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
const A = a.access_token

const h0 = await health()
if (h0.status !== 200) {
  record('env', 'misc-health', {
    title: '环境不可用，未验证：补充 UI 场景前 health 非 200',
    actual: `HTTP ${h0.status} ${h0.text ?? h0.error}`,
  })
  process.exit(2)
}

const fixPath = path.resolve('e2e', '_review-tester2-fixtures', 'dedupe.docx')
const alphaPath = path.resolve('e2e', '_review-tester2-fixtures', 'alpha.docx')

const { browser, ctx, page, log } = await launch()
try {
  await uiLogin(page, state.userA.username, state.password)

  /* ---- B：UI 上第二次上传同一内容，提示复用 ---- */
  await page.getByRole('button', { name: '打开笔记本 A-去重乙' }).click()
  await page.getByRole('button', { name: '← 返回笔记本' }).waitFor({ timeout: 15000 })
  await page.locator('.file-panel__item').first().waitFor({ timeout: 15000 }).catch(() => {})
  const beforeCount = await page.locator('.file-panel__item').count()
  await page.locator('.file-panel__input').setInputFiles(fixPath)
  await page.locator('.file-panel__feedback').waitFor({ timeout: 60000 }).catch(() => {})
  const feedback = (await page.locator('.file-panel__feedback').innerText().catch(() => '')).trim()
  const afterCount = await page.locator('.file-panel__item').count()
  await shot(page, 'misc-01-dedup-feedback')
  record(feedback.includes('复用') && afterCount === beforeCount + 1 ? 'ok' : 'confirmed', 'B-ui-dedup-feedback', {
    title: '同一份文件第二次上传到另一个笔记本时的 UI 提示',
    expected: '提示「内容已存在，直接复用」；文件列表 +1 条（同一个文件）',
    actual: `feedback=${JSON.stringify(feedback)} files=${beforeCount}→${afterCount}`,
    severity: feedback.includes('复用') ? 'N/A' : '一般',
  })

  /* ---- G：没答完再发一条 ---- */
  await page.getByRole('button', { name: '← 返回笔记本' }).click()
  await sleep(800)
  await page.getByRole('button', { name: '打开笔记本 A-对话与时间' }).click()
  await page.getByRole('button', { name: '← 返回笔记本' }).waitFor({ timeout: 15000 })
  await page.getByRole('button', { name: '新对话' }).first().click()
  const streamCount = () => log.requests.filter((r) => r.includes('/chat/stream')).length
  await page.getByLabel('消息输入框').fill('第一问：慢一点回答')
  const beforeFirst = streamCount()
  await page.getByRole('button', { name: '发送' }).click()
  await page.getByRole('button', { name: '取消' }).waitFor({ timeout: 15000 }).catch(() => {})
  const cancelVisible = await page.getByRole('button', { name: '取消' }).isVisible().catch(() => false)
  const afterFirst = streamCount()
  // 生成中再输入并按 Enter
  const editable = await page.getByLabel('消息输入框').isEditable().catch(() => null)
  await page.getByLabel('消息输入框').fill('第二问：答到一半再发')
  await page.getByLabel('消息输入框').press('Enter')
  await sleep(2500)
  const afterSecond = streamCount()
  await shot(page, 'misc-02-send-while-loading')
  await page.getByRole('button', { name: '取消' }).click().catch(() => {})
  await sleep(500)
  record(
    cancelVisible && afterFirst - beforeFirst === 1 && afterSecond === afterFirst
      ? 'ok'
      : 'confirmed',
    'G-send-while-streaming',
    {
      title: '回答没答完时再输入并按 Enter',
      expected: '不发起第二个 /chat/stream 请求；发送按钮被「取消」替代',
      actual: `cancelVisible=${cancelVisible} editable=${editable} streams=${beforeFirst}→${afterFirst}→${afterSecond}`,
      severity: '一般',
    },
  )

  /* ---- I：文件名里的 HTML ---- */
  await page.getByRole('button', { name: '← 返回笔记本' }).click()
  await sleep(800)
  await page.getByRole('button', { name: '打开笔记本 A-输入渲染' }).click()
  await page.getByRole('button', { name: '← 返回笔记本' }).waitFor({ timeout: 15000 })
  await page.locator('.file-panel__item').first().waitFor({ timeout: 15000 }).catch(() => {})
  const evilName = '<img src=x onerror=alert(1)>.docx'
  await page.locator('.file-panel__input').setInputFiles({
    name: evilName,
    mimeType: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    buffer: fs.readFileSync(alphaPath),
  })
  await page.locator('.file-panel__item').filter({ hasText: 'onerror' }).first().waitFor({ timeout: 60000 }).catch(() => {})
  await sleep(800)
  const nameLoc = page.locator('.file-panel__name').filter({ hasText: 'onerror' }).first()
  const nameHtml = await nameLoc.innerHTML().catch(() => '')
  const nameText = await nameLoc.innerText().catch(() => '')
  const hasImg = (await nameLoc.locator('img').count().catch(() => 0)) > 0
  await shot(page, 'misc-03-filename-xss')
  record(!hasImg && !/<img/i.test(nameHtml) && nameText.includes('onerror=alert(1)') ? 'ok' : 'confirmed', 'I-filename-xss', {
    title: '文件名里的 HTML 不被当标签渲染',
    expected: '按纯文本显示，文件项里没有 img 元素',
    actual: `hasImg=${hasImg} nameHtml=${nameHtml.slice(0, 200)} nameText=${nameText}`,
    severity: '严重',
    evidence: { nameHtml },
  })

  // 该笔记本只有一个文件（同一份 alpha 的显示名被改成这句）；确认原始切片仍在
  const detail = await getNotebook(A, state.notebooks.render)
  record('ok', 'misc-filename-detail', {
    title: '上传后文件列表（文件名已按纯文本保存）',
    actual: JSON.stringify(detail.json?.files),
  })

  record('ok', 'misc-console', {
    title: '补充 UI 场景的控制台',
    actual: `console=${JSON.stringify(log.console.slice(-8))} pageerror=${JSON.stringify(log.pageerror.slice(-8))} dialogs=${JSON.stringify(log.dialogs)}`,
  })
} catch (e) {
  const h = await health()
  record(h.status === 200 ? 'unconfirmed' : 'env', 'misc-exception', {
    title: '补充 UI 场景脚本异常',
    actual: String(e).slice(0, 500),
    evidence: { console: log.console.slice(-10), pageerror: log.pageerror.slice(-10), net: log.net.slice(-10) },
  })
  await shot(page, 'misc-99-exception').catch(() => {})
}
await browser.close()
console.log('DONE misc ui')
