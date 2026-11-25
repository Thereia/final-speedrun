// 试题集真链路验证：真后端 + 真 LLM，不用任何 route mock。
// 用法：BASE_URL=http://localhost:5173 BACKEND_URL=http://127.0.0.1:8000 node e2e/quiz-sets-real.mjs
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.env.BASE_URL ?? 'http://localhost:5173'
const BACKEND = process.env.BACKEND_URL ?? 'http://127.0.0.1:8000'
const SHOT = 'e2e/shots/quiz-sets-real'
mkdirSync(SHOT, { recursive: true })

const user = `qs${Date.now().toString(36).slice(-6)}`
const pwd = 'QsChain12345!'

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

await page.route(
  (u) => u.pathname.startsWith('/api/'),
  async (route) => {
    const url = new URL(route.request().url())
    const res = await route.fetch({ url: BACKEND + url.pathname + url.search })
    route.fulfill({ response: res })
  },
)

// 前置：注册 + 建笔记本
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
  const nb = await fetch('/api/notebooks', {
    method: 'POST',
    headers: { Authorization: `Bearer ${a.json.access_token}`, 'Content-Type': 'application/json' },
    body: JSON.stringify({ title: '试题集真链路' }),
  })
  const nbBody = nb.ok ? await nb.json() : null
  return { token: a.json.access_token, notebookId: nbBody?.notebook_id }
}, { u: user, p: pwd })
report('准备：注册 + 建笔记本', !!prep.token && !!prep.notebookId, JSON.stringify(prep).slice(0, 120))

await page.evaluate(
  ({ t, n }) => {
    localStorage.setItem('access_token', t)
    localStorage.setItem('refresh_token', t)
    localStorage.setItem('username', 'qs-chain')
    localStorage.setItem('notebook_active_id', n)
  },
  { t: prep.token, n: prep.notebookId },
)

await page.goto(`${BASE}/`, { waitUntil: 'networkidle' })
await page.waitForTimeout(1500)
await page.screenshot({ path: `${SHOT}/01-empty.png` })
report('产物区空态（还没有试题集）', (await page.locator('.artifact-rail').innerText()).includes('还没有试题集'))

// 真生成：1 道 easy
await page.locator('.artifact-rail__generate').first().click()
await page.waitForSelector('.quiz-generate__panel')
await page.locator('.quiz-generate__count').fill('1')
await page.locator('.quiz-generate__difficulty', { hasText: '简单' }).click()
await page.screenshot({ path: `${SHOT}/02-dialog.png` })

const t0 = Date.now()
await page.locator('.quiz-generate__confirm').click()

// 立刻应是灰卡（不等生成完成）
let sawGray = false
const grayDeadline = Date.now() + 15000
while (Date.now() < grayDeadline) {
  const tags = await page.locator('.artifact-rail__tag', { hasText: '生成中' }).count()
  if (tags > 0) {
    sawGray = true
    break
  }
  await page.waitForTimeout(400)
}
await page.screenshot({ path: `${SHOT}/03-gray.png` })
report('点生成后立刻出现「生成中」灰卡', sawGray)

const grayText = sawGray ? await page.locator('.artifact-rail__row').first().innerText() : ''
report('灰卡带进度 x/y', /已生成\s*\d+\/\d+/.test(grayText) || /\d+\/\d+/.test(grayText), grayText.replace(/\n/g, ' | ').slice(0, 100))

// 等它变成完成卡（真 LLM 出题）
let completed = false
const doneDeadline = Date.now() + 240000
while (Date.now() < doneDeadline) {
  await page.waitForTimeout(2000)
  const rows = await page.locator('.artifact-rail__row').count()
  if (rows === 0) continue
  const text = await page.locator('.artifact-rail__row').first().innerText()
  if (text.includes('生成失败') || text.includes('失败')) {
    report('真链路生成成功（没有失败卡）', false, text.replace(/\n/g, ' | ').slice(0, 120))
    break
  }
  const stillGenerating = await page.locator('.artifact-rail__tag', { hasText: '生成中' }).count()
  if (stillGenerating === 0 && /题/.test(text)) {
    completed = true
    break
  }
}
const genSeconds = ((Date.now() - t0) / 1000).toFixed(1)
await page.screenshot({ path: `${SHOT}/04-completed.png` })
report('灰卡变成完成卡', completed, `耗时=${genSeconds}s`)

const cardText = await page.locator('.artifact-rail__row').first().innerText()
report('完成卡显示「N 题 · 难度 · 时间」', /题/.test(cardText) && /(简单|中等|困难)/.test(cardText), cardText.replace(/\n/g, ' | ').slice(0, 120))

// 点开 → 详情页
await page.locator('.artifact-rail__item').first().click()
await page.waitForTimeout(1500)
await page.screenshot({ path: `${SHOT}/05-detail.png` })
report('进入试题集详情页', /\/quiz-sets\//.test(page.url()), page.url())

const detailText = await page.locator('body').innerText()
report('详情页有统计与题目', /正确率|已做|题/.test(detailText) && detailText.length > 100, `len=${detailText.length}`)

// 做题
const optionCount = await page.locator('.quiz-set-question__option').count()
if (optionCount > 0) {
  await page.locator('.quiz-set-question__option').first().click()
} else {
  const input = page.locator('.quiz-set-question__input')
  if (await input.count()) await input.fill('随便写一个答案')
}
const submit = page.locator('.quiz-set-question__submit').first()
if (await submit.count()) {
  await submit.click()
  await page.waitForTimeout(2500)
  await page.screenshot({ path: `${SHOT}/06-answered.png` })
  const afterText = await page.locator('body').innerText()
  report('提交后显示对错与标准答案', /答对|答错/.test(afterText) && /标准答案/.test(afterText), afterText.slice(0, 80).replace(/\n/g, ' | '))

  // 刷新后必须仍然是已答状态（这条曾漏测，用户因此反馈"答完刷新又变没答"）
  await page.reload({ waitUntil: 'networkidle' })
  await page.waitForTimeout(1500)
  await page.screenshot({ path: `${SHOT}/07-reloaded.png` })
  const formsAfterReload = await page.locator('.quiz-set-question__form').count()
  const resultsAfterReload = await page.locator('.quiz-set-question__result').count()
  report('刷新后已答题不再出现答题表单', formsAfterReload === 0, `form=${formsAfterReload} result=${resultsAfterReload}`)
  const reloadedText = await page.locator('body').innerText()
  report('刷新后仍显示对错与标准答案', /答对|答错/.test(reloadedText) && /标准答案/.test(reloadedText))
} else {
  report('题目有提交按钮', false, '未找到 .quiz-set-question__submit')
}

// 回工作台，产物区还在
await page.goto(`${BASE}/`, { waitUntil: 'networkidle' })
await page.waitForTimeout(1200)
report('回工作台后产物区仍有那张套卡', (await page.locator('.artifact-rail__row').count()) >= 1)

report('页面无 pageerror', pageErrors.length === 0, pageErrors.join(' | ').slice(0, 200))
const realErrors = consoleErrors.filter((t) => !/Failed to load resource/.test(t))
report('页面无 JS 级 console error', realErrors.length === 0, realErrors.join(' | ').slice(0, 200))

console.log(`\n截图目录：${SHOT}`)
console.log(failures === 0 ? '结果：全部通过（真后端 + 真 LLM）' : `结果：${failures} 项失败`)
await browser.close()
