// 做题历史页面浏览器验证（真实 Chromium + 真实后端）
// 用法：BASE_URL=http://localhost:5199 BACKEND_URL=http://127.0.0.1:8010 node e2e/quiz-history-verify.mjs
//
// 阶段 A：真实后端，验证 /api/user/quiz-history 的契约（状态码 + 字段）
// 阶段 B：新开 context（避免 404 被浏览器缓存污染），canned 数据验证页面渲染
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.env.BASE_URL ?? 'http://localhost:5173'
const BACKEND = process.env.BACKEND_URL ?? 'http://127.0.0.1:8010'
const SHOT_DIR = 'e2e/shots/quiz-history'
mkdirSync(SHOT_DIR, { recursive: true })

const USER = { username: 'qverify', password: 'Quiz12345!' }
const isApi = (u) => u.pathname.startsWith('/api/')
const isQuizHistory = (u) => u.pathname === '/api/user/quiz-history'

let failures = 0
/** 阶段 A 拿到的真 token，后面阶段复用它进登录态 */
let realToken = null
function report(label, ok, extra = '') {
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${label}${extra ? '  ' + extra : ''}`)
  if (!ok) {
    failures += 1
    process.exitCode = 1
  }
}

const browser = await chromium.launch()

function watch(page, sink) {
  page.on('console', (m) => {
    if (m.type() === 'error') sink.consoleErrors.push(m.text())
  })
  page.on('pageerror', (e) =>
    sink.pageErrors.push(e.stack ? e.stack.split('\n').slice(0, 6).join(' <- ') : String(e)),
  )
  page.on('response', (r) => {
    if (r.status() >= 400) sink.failedUrls.push(`${r.status()} ${r.url()}`)
  })
}

// 把 /api/** 转到另起的后端（8010），不动用户正在跑的 8000 实例
async function proxyApiToBackend(page) {
  await page.route(isApi, async (route) => {
    const url = new URL(route.request().url())
    const res = await route.fetch({ url: BACKEND + url.pathname + url.search })
    route.fulfill({ response: res })
  })
}

// ---------- 阶段 A：真实后端 API 契约 ----------
{
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } })
  const page = await ctx.newPage()
  const sink = { consoleErrors: [], pageErrors: [], failedUrls: [] }
  watch(page, sink)
  await proxyApiToBackend(page)

  await page.goto(`${BASE}/`, { waitUntil: 'domcontentloaded' })

  const auth = await page.evaluate(async ({ u, p }) => {
    const post = async (path, body) => {
      const r = await fetch(path, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
      const text = await r.text()
      let json = null
      try { json = JSON.parse(text) } catch { /* 非 JSON 响应 */ }
      return { status: r.status, json, text: text.slice(0, 160) }
    }
    let res = await post('/api/auth/register', { username: u, password: p })
    if (!res.json?.access_token) res = await post('/api/auth/login', { username: u, password: p })
    return res
  }, { u: USER.username, p: USER.password })

  report('注册/登录拿到 token', !!auth.json?.access_token, `status=${auth.status} ${auth.json?.access_token ? '' : auth.text}`)
  const token = auth.json?.access_token
  realToken = token

  const apiShape = await page.evaluate(async (t) => {
    const r = await fetch('/api/user/quiz-history?limit=20&offset=0', {
      headers: { Authorization: `Bearer ${t}` },
    })
    const text = await r.text()
    let json = null
    try { json = JSON.parse(text) } catch { /* ignore */ }
    return { status: r.status, json, text: text.slice(0, 160) }
  }, token)

  report('GET /api/user/quiz-history 返回 200', apiShape.status === 200, `status=${apiShape.status} ${apiShape.status !== 200 ? apiShape.text : ''}`)
  const sum = apiShape.json?.summary
  report(
    'summary 含 5 个约定字段',
    !!sum && ['total_attempts', 'unique_quizzes', 'total_correct', 'overall_accuracy', 'by_difficulty'].every((k) => k in sum),
    JSON.stringify(sum ?? null),
  )
  report('history 是数组、pagination 存在', Array.isArray(apiShape.json?.history) && !!apiShape.json?.pagination)

  await ctx.close()
}

// ---------- 阶段 B：页面渲染（canned 数据） ----------
const CANNED = {
  summary: {
    total_attempts: 6,
    unique_quizzes: 3,
    total_correct: 2,
    overall_accuracy: 0.667,
    by_difficulty: {
      easy: { total_attempts: 3, unique_quizzes: 1, correct: 2, accuracy: 0.667 },
      medium: { total_attempts: 1, unique_quizzes: 1, correct: 1, accuracy: 1.0 },
      hard: { total_attempts: 1, unique_quizzes: 1, correct: 0, accuracy: 0.0 },
    },
  },
  history: [
    {
      quiz_id: '11111111-1111-1111-1111-111111111111',
      type: 'material_quiz',
      question: '正则表达式与 DFA 的等价转换有哪几步？',
      difficulty: 'easy',
      is_correct: true,
      user_answer: '先构造 NFA，再子集构造',
      correct_answer: '先构造 NFA，再子集构造',
      time_spent_seconds: 95,
      attempt_number: 3,
      created_at: '2026-11-25T10:00:00Z',
      notebook_id: '22222222-2222-2222-2222-222222222222',
    },
    {
      quiz_id: '11111111-1111-1111-1111-111111111111',
      type: 'material_quiz',
      question: '正则表达式与 DFA 的等价转换有哪几步？',
      difficulty: 'easy',
      is_correct: false,
      user_answer: '不知道，跳过',
      correct_answer: '先构造 NFA，再子集构造',
      time_spent_seconds: 30,
      attempt_number: 1,
      created_at: '2026-11-22T10:00:00Z',
      notebook_id: '22222222-2222-2222-2222-222222222222',
    },
    {
      quiz_id: '33333333-3333-3333-3333-333333333333',
      type: 'past_exam_quiz',
      question: 'LR(1) 与 SLR(1) 的区别？',
      difficulty: 'medium',
      is_correct: true,
      user_answer: '向前看符不同',
      correct_answer: '向前看符不同',
      time_spent_seconds: 210,
      attempt_number: 1,
      created_at: '2026-11-24T09:00:00Z',
      notebook_id: '22222222-2222-2222-2222-222222222222',
    },
    {
      quiz_id: '44444444-4444-4444-4444-444444444444',
      type: 'material_quiz',
      question: '消除左递归的通用形式？',
      difficulty: 'hard',
      is_correct: false,
      user_answer: '不知道',
      correct_answer: "A -> Aa | b 改写为 A -> bA', A' -> aA' | ε",
      time_spent_seconds: 40,
      attempt_number: 1,
      created_at: '2026-11-23T20:00:00Z',
      notebook_id: '22222222-2222-2222-2222-222222222222',
    },
  ],
  pagination: { total: 3, limit: 20, offset: 0 },
}

const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } })
const page = await ctx.newPage()
const sink = { consoleErrors: [], pageErrors: [], failedUrls: [] }
watch(page, sink)
await proxyApiToBackend(page)
await page.route(isQuizHistory, (route) =>
  route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(CANNED) }),
)

// 先落地同源，再写入 token
await page.goto(`${BASE}/`, { waitUntil: 'domcontentloaded' })
await page.evaluate(() => {
  localStorage.setItem('access_token', 'dummy-token-for-render')
  localStorage.setItem('refresh_token', 'dummy-token-for-render')
  localStorage.setItem('username', 'qverify')
})

await page.goto(`${BASE}/user/quiz-history`, { waitUntil: 'networkidle' })
await page.waitForTimeout(1200)
await page.screenshot({ path: `${SHOT_DIR}/01-page.png`, fullPage: true })

report('页面无 pageerror', sink.pageErrors.length === 0, sink.pageErrors.join(' | '))
report('页面无 console error', sink.consoleErrors.length === 0, sink.consoleErrors.slice(0, 3).join(' | '))

const visibleText = (await page.locator('body').innerText()).trim()
report('页面不是空白（有可见文案）', visibleText.length > 20, `len=${visibleText.length}`)

const cards = await page.locator('.stat-card').count()
report('统计卡片 3 张', cards === 3, `got=${cards}`)

const diffCards = await page.locator('.difficulty-card').count()
report('难度分类卡片 3 张（easy/medium/hard）', diffCards === 3, `got=${diffCards}`)

const rows = await page.locator('tbody tr').count()
report('历史表 3 行', rows === 3, `got=${rows}`)

const statValues = await page.locator('.stat-value').allInnerTexts()
report('统计数字为 3 / 2 / 66.7%', statValues.join('|').replace(/\s/g, '') === '3|2|66.7%', `got=${JSON.stringify(statValues)}`)

const expandBtn = page.locator('tbody tr').first().locator('button').first()
if (await expandBtn.count()) {
  const before = await page.locator('tbody tr').count()
  await expandBtn.click()
  await page.waitForTimeout(400)
  await page.screenshot({ path: `${SHOT_DIR}/02-expand.png`, fullPage: true })
  const after = await page.locator('tbody tr').count()
  report('点击展开后列表变化（同题多次尝试可见）', after !== before, `before=${before} after=${after}`)
} else {
  report('历史表行内有展开按钮', false, '未找到 button')
}

// 空态
await page.unroute(isQuizHistory)
await page.route(isQuizHistory, (route) =>
  route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({
      summary: { total_attempts: 0, unique_quizzes: 0, total_correct: 0, overall_accuracy: 0, by_difficulty: {} },
      history: [],
      pagination: { total: 0, limit: 20, offset: 0 },
    }),
  }),
)
sink.pageErrors.length = 0
await page.reload({ waitUntil: 'networkidle' })
await page.waitForTimeout(800)
await page.screenshot({ path: `${SHOT_DIR}/03-empty.png`, fullPage: true })
report('空数据时不报错且页面可见', sink.pageErrors.length === 0 && (await page.locator('body').innerText()).trim().length > 0, sink.pageErrors.join(' | '))

// ---------- 阶段 C：加了 router 之后，主工作台（/）不能坏 ----------
sink.pageErrors.length = 0
sink.consoleErrors.length = 0
await page.unroute(isQuizHistory)
await page.goto(`${BASE}/`, { waitUntil: 'networkidle' })
await page.waitForTimeout(1200)
await page.screenshot({ path: `${SHOT_DIR}/04-appshell.png`, fullPage: true })
const shellText = (await page.locator('body').innerText()).trim()
report('主工作台 / 仍能渲染（router-view 没弄坏 AppShell）', shellText.length > 20, `len=${shellText.length}`)
report('主工作台无 pageerror', sink.pageErrors.length === 0, sink.pageErrors.join(' | '))

// ---------- 阶段 D：从工作台点进做题历史（真实入口，不是手敲 URL） ----------
{
  await page.goto(`${BASE}/`, { waitUntil: 'domcontentloaded' })
  await page.evaluate((t) => {
    localStorage.setItem('access_token', t)
    localStorage.setItem('refresh_token', t)
    localStorage.setItem('username', 'qverify')
  }, realToken ?? 'dummy')
  await page.goto(`${BASE}/`, { waitUntil: 'networkidle' })
  await page.waitForTimeout(1200)
  sink.pageErrors.length = 0
  const trigger = page.locator('.account__trigger')
  const hasMenu = await trigger.count()
  if (hasMenu) {
    await trigger.click()
    const item = page.locator('.account__item', { hasText: '做题历史' })
    const hasItem = await item.count()
    report('账户菜单里有「做题历史」入口', hasItem > 0)
    if (hasItem) {
      await item.first().click()
      await page.waitForTimeout(800)
      report('点入口后路由到 /user/quiz-history', new URL(page.url()).pathname === '/user/quiz-history', page.url())
      const cardsAfterNav = await page.locator('.stat-card').count()
      report('进入后渲染统计卡片', cardsAfterNav === 3, `got=${cardsAfterNav}`)
      await page.screenshot({ path: `${SHOT_DIR}/05-via-menu.png`, fullPage: true })
    }
  } else {
    report('工作台有账户菜单', false, '未渲染（可能是未登录态）')
  }
}

console.log('\n--- console errors ---')
console.log(sink.consoleErrors.length ? [...new Set(sink.consoleErrors)].join('\n') : '(none)')
console.log('--- page errors ---')
console.log(sink.pageErrors.length ? sink.pageErrors.join('\n') : '(none)')
console.log('--- 4xx/5xx 请求 ---')
console.log(sink.failedUrls.length ? [...new Set(sink.failedUrls)].slice(0, 12).join('\n') : '(none)')
console.log(`\n截图目录：${SHOT_DIR}`)
console.log(failures === 0 ? '\n结果：全部通过' : `\n结果：${failures} 项失败`)

await browser.close()
