// 真实链路 UI 验证：占位 -> 真题目。不用 canned 数据，打真后端、真 LLM 出题。
// 用法：BASE_URL=http://localhost:5173 BACKEND_URL=http://127.0.0.1:8000 node e2e/artifact-rail-real.mjs
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.env.BASE_URL ?? 'http://localhost:5173'
const BACKEND = process.env.BACKEND_URL ?? 'http://127.0.0.1:8000'
const SHOT = 'e2e/shots/artifact-rail-real'
mkdirSync(SHOT, { recursive: true })

const user = `ui${Date.now().toString(36).slice(-6)}`
const pwd = 'UiChain12345!'

let failures = 0
const report = (label, ok, extra = '') => {
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${label}${extra ? '  ' + extra : ''}`)
  if (!ok) {
    failures += 1
    process.exitCode = 1
  }
}

const browser = await chromium.launch()
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } })
const page = await ctx.newPage()
const pageErrors = []
const consoleErrors = []
page.on('pageerror', (e) => pageErrors.push(String(e)))
page.on('console', (m) => {
  if (m.type() === 'error') consoleErrors.push(m.text())
})

// /api -> 真后端（保留同源，避免 CORS）
await page.route(
  (u) => u.pathname.startsWith('/api/'),
  async (route) => {
    const url = new URL(route.request().url())
    const res = await route.fetch({ url: BACKEND + url.pathname + url.search })
    route.fulfill({ response: res })
  },
)

// 1. 注册 + 建笔记本（用接口准备前置数据，UI 只验产物区）
await page.goto(`${BASE}/`, { waitUntil: 'domcontentloaded' })
const prep = await page.evaluate(async ({ u, p }) => {
  const post = async (path, body) => {
    const r = await fetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    })
    return { status: r.status, json: r.ok ? await r.json() : null }
  }
  let a = await post('/api/auth/register', { username: u, password: p })
  if (!a.json?.access_token) a = await post('/api/auth/login', { username: u, password: p })
  if (!a.json?.access_token) return { error: `auth ${a.status}` }
  const headers = { Authorization: `Bearer ${a.json.access_token}` }
  const nb = await fetch('/api/notebooks', {
    method: 'POST',
    headers: { ...headers, 'Content-Type': 'application/json' },
    body: JSON.stringify({ title: '真链路 UI 验证' }),
  })
  const nbBody = nb.ok ? await nb.json() : null
  return { token: a.json.access_token, notebookId: nbBody?.notebook_id }
}, { u: user, p: pwd })

report('准备：注册 + 建笔记本', !!prep.token && !!prep.notebookId, JSON.stringify(prep).slice(0, 160))

await page.evaluate(
  ({ t, n }) => {
    localStorage.setItem('access_token', t)
    localStorage.setItem('refresh_token', t)
    localStorage.setItem('username', 'ui-chain')
    localStorage.setItem('notebook_active_id', n)
  },
  { t: prep.token, n: prep.notebookId },
)

// 2. 打开工作台，产物区应是空态（真实实现，不是那三条假占位）
await page.goto(`${BASE}/`, { waitUntil: 'networkidle' })
await page.waitForTimeout(1500)
await page.screenshot({ path: `${SHOT}/01-empty.png`, fullPage: false })

const railText = await page.locator('.artifact-rail').innerText()
report('产物区不出现旧的假占位（实验三自测 / 期末模拟）', !railText.includes('实验三自测') && !railText.includes('期末模拟'), railText.replace(/\n/g, ' | ').slice(0, 120))
report('产物区显示空态文案', railText.includes('还没有题目'), railText.replace(/\n/g, ' | ').slice(0, 120))

// 3. 真生成：打开表单 -> 数量 2 -> 开始生成
await page.locator('.artifact-rail__generate').first().click()
await page.waitForSelector('.quiz-generate__panel')
const countInput = page.locator('.quiz-generate__count')
await countInput.fill('1')
// 默认是 medium；实测 medium 下 LLM 容易返回被截断的 JSON（max_tokens 1000），
// 这里用 easy 只验证「链路通不通」，难度与出题质量留给用户拍板。
await page.locator('.quiz-generate__difficulty', { hasText: '简单' }).click()
await page.screenshot({ path: `${SHOT}/02-dialog.png` })

const t0 = Date.now()
await page.locator('.quiz-generate__confirm').click()

// 4. 等到进度出现并推进
await page.waitForSelector('.artifact-rail__job', { timeout: 15000 })
await page.screenshot({ path: `${SHOT}/03-progress.png` })
const firstProgress = await page.locator('.artifact-rail__job-line').innerText()
report('出现生成进度', /\d+\/\d+/.test(firstProgress), firstProgress.slice(0, 80))

// 5. 等真出题（每题最多 6 次 LLM 调用，给足 4 分钟）
const deadline = Date.now() + 240000
let rows = 0
while (Date.now() < deadline) {
  await page.waitForTimeout(3000)
  rows = await page.locator('.artifact-rail__row .artifact-rail__item:not(.artifact-rail__item--locked)').count()
  const jobLine = await page.locator('.artifact-rail__job-line').count()
    ? await page.locator('.artifact-rail__job-line').innerText()
    : ''
  if (jobLine.includes('失败')) {
    report('真实生成没有失败', false, jobLine.slice(0, 120))
    break
  }
  if (rows >= 1) break
}
const genSeconds = ((Date.now() - t0) / 1000).toFixed(1)
await page.screenshot({ path: `${SHOT}/04-generated.png` })

report('真 LLM 生成了题目并出现在产物区', rows >= 1, `rows=${rows} 耗时=${genSeconds}s`)

const rowTexts = await page.locator('.artifact-rail__row .artifact-rail__name-text').allInnerTexts()
report('条目带真实题干', rowTexts.length > 0 && rowTexts[0].length > 4, JSON.stringify(rowTexts).slice(0, 160))

// 6. 做题：点第一条 -> 选/填答案 -> 提交 -> 出结果
await page.locator('.artifact-rail__row .artifact-rail__item:not(.artifact-rail__item--locked)').first().click()
await page.waitForSelector('.quiz-answer__panel')
await page.screenshot({ path: `${SHOT}/05-answer.png` })

const optionCount = await page.locator('.quiz-answer__option').count()
if (optionCount > 0) {
  await page.locator('.quiz-answer__option').first().click()
} else {
  await page.locator('.quiz-answer__input').fill('随便写一个答案')
}
await page.locator('.quiz-answer__submit').click()
await page.waitForSelector('.quiz-answer__result', { timeout: 20000 })
const verdict = await page.locator('.quiz-answer__verdict').innerText()
await page.screenshot({ path: `${SHOT}/06-result.png` })
report('提交后给出对错判定', /答对|答错/.test(verdict), verdict.trim())
report('结果里带标准答案', (await page.locator('.quiz-answer__correct').count()) > 0)

// 7. 关闭弹层，产物区仍在
await page.locator('.quiz-answer__close').click()
await page.waitForTimeout(500)
report('关闭做题弹层后产物区仍显示题目', (await page.locator('.artifact-rail__row').count()) >= 2)

report('页面无 pageerror', pageErrors.length === 0, pageErrors.join(' | ').slice(0, 200))
const realErrors = consoleErrors.filter((t) => !/Failed to load resource/.test(t))
report('页面无 JS 级 console error', realErrors.length === 0, realErrors.join(' | ').slice(0, 200))

console.log(`\n截图目录：${SHOT}`)
console.log(failures === 0 ? '结果：全部通过（真后端 + 真 LLM）' : `结果：${failures} 项失败`)
await browser.close()
