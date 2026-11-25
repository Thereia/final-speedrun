// 左栏「产物」区（题目集）浏览器验证：真实 Chromium + 真实后端 + canned 数据
// 用法：BASE_URL=http://localhost:5180 BACKEND_URL=http://127.0.0.1:8030 node e2e/artifact-rail-verify.mjs
//
// 阶段 A：真实后端，验证 GET /api/quizzes 与 generate-job 的契约（不触发 LLM）
// 阶段 B：canned 路由，验证产物区四条路径（真实列表 / 做题 / 生成进度 / 空态 / 失败态）
//
// 为什么用 canned：真实出题要调 LLM（每题最多 6 次调用），跑一遍用例要分钟级且结果不稳；
// 界面的三条路径不需要真 LLM 也能验。真实契约在阶段 A 单独验。
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.env.BASE_URL ?? 'http://localhost:5180'
const BACKEND = process.env.BACKEND_URL ?? 'http://127.0.0.1:8030'
const SHOT_DIR = 'e2e/shots/artifact-rail'
mkdirSync(SHOT_DIR, { recursive: true })

const USER = { username: 'artverify', password: 'Quiz12345!' }
const NOTEBOOK_TITLE = '产物验证'

// 用谓词而不是 '**/api/**'：glob 会把 Vite 的 /src/api/*.ts 模块一起拦掉，页面直接白屏
const isApi = (u) => u.pathname.startsWith('/api/')
const isQuizList = (u) => u.pathname === '/api/quizzes'
const isCreateJob = (u) => u.pathname.startsWith('/api/notebooks/') && u.pathname.endsWith('/quizzes/generate-job')
const isJobStatus = (u) =>
  u.pathname.startsWith('/api/notebooks/') && /\/quizzes\/generate-job\/[^/]+$/.test(u.pathname)
const isSubmit = (u) => /\/quizzes\/[^/]+\/submit$/.test(u.pathname)

let failures = 0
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
    if (m.type() !== 'error') {
      return
    }
    // 失败态那一阶段是我们自己用 500 造出来的，Chromium 会把它记成 console error：
    // 只放行这一条「资源加载失败」，其它日志照旧算失败
    if (sink.allowExpectedResourceError && m.text().startsWith('Failed to load resource')) {
      sink.expectedErrors.push(m.text())
      return
    }
    sink.consoleErrors.push(m.text())
  })
  page.on('pageerror', (e) =>
    sink.pageErrors.push(e.stack ? e.stack.split('\n').slice(0, 6).join(' <- ') : String(e)),
  )
}

// 把 /api/** 转到另起的后端（8030），不动别人占用的 8000 实例
async function proxyApiToBackend(page) {
  await page.route(isApi, async (route) => {
    const url = new URL(route.request().url())
    const res = await route.fetch({ url: BACKEND + url.pathname + url.search })
    route.fulfill({ response: res })
  })
}

// ---------- 阶段 A：真实后端契约 ----------
let realToken = null
{
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } })
  const page = await ctx.newPage()
  const sink = { consoleErrors: [], pageErrors: [] }
  watch(page, sink)
  await proxyApiToBackend(page)

  await page.goto(`${BASE}/`, { waitUntil: 'domcontentloaded' })

  // 注册 / 登录 + 建一本笔记本，全部走页面里的 fetch（同源、带代理）
  const setup = await page.evaluate(
    async ({ u, p, title }) => {
      const post = async (path, body) => {
        const r = await fetch(path, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        })
        const text = await r.text()
        let json = null
        try { json = JSON.parse(text) } catch { /* 非 JSON */ }
        return { status: r.status, json, text: text.slice(0, 160) }
      }

      let auth = await post('/api/auth/register', { username: u, password: p })
      if (!auth.json?.access_token) {
        auth = await post('/api/auth/login', { username: u, password: p })
      }
      const token = auth.json?.access_token ?? null
      if (!token) {
        return { auth, notebookId: null }
      }

      const headers = { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' }
      const listRes = await fetch('/api/notebooks', { headers })
      const list = listRes.ok ? await listRes.json() : { notebooks: [] }
      const existing = (list.notebooks ?? []).find((n) => n.title === title)
      if (existing) {
        return { auth, notebookId: existing.notebook_id }
      }
      const created = await fetch('/api/notebooks', {
        method: 'POST',
        headers,
        body: JSON.stringify({ title }),
      })
      const createdJson = created.ok ? await created.json() : null
      return { auth, notebookId: createdJson?.notebook_id ?? null }
    },
    { u: USER.username, p: USER.password, title: NOTEBOOK_TITLE },
  )

  realToken = setup.auth?.json?.access_token ?? null
  report('注册/登录拿到 token', !!realToken, setup.auth ? `status=${setup.auth.status}` : 'no response')
  report('测试用户有一本可用笔记本', !!setup.notebookId, String(setup.notebookId))

  if (realToken && setup.notebookId) {
    const contract = await page.evaluate(
      async ({ token, notebookId }) => {
        const get = async (path) => {
          const r = await fetch(path, { headers: { Authorization: `Bearer ${token}` } })
          const text = await r.text()
          let json = null
          try { json = JSON.parse(text) } catch { /* ignore */ }
          return { status: r.status, json, text: text.slice(0, 160) }
        }
        const list = await get(`/api/quizzes?notebook_id=${notebookId}&limit=10&offset=0`)
        // 随便一个 uuid：job 不存在时必须是 404（证明路由在、鉴权在、不泄漏别人的 job）
        const job = await get(
          `/api/notebooks/${notebookId}/quizzes/generate-job/11111111-1111-1111-1111-111111111111`,
        )
        // count=0：后端在调度 worker 之前就拒绝，不会真的调 LLM
        const bad = await fetch(`/api/notebooks/${notebookId}/quizzes/generate-job`, {
          method: 'POST',
          headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
          body: JSON.stringify({ count: 0, difficulty: 'easy', quiz_type: 'material_quiz' }),
        })
        return { list, job, badStatus: bad.status }
      },
      { token: realToken, notebookId: setup.notebookId },
    )

    report(
      'GET /api/quizzes 返回 200 且形状为 { quizzes[], pagination }',
      contract.list.status === 200 &&
        Array.isArray(contract.list.json?.quizzes) &&
        !!contract.list.json?.pagination,
      `status=${contract.list.status} ${contract.list.status !== 200 ? contract.list.text : ''}`,
    )
    report(
      '不存在的 job 查进度返回 404',
      contract.job.status === 404,
      `status=${contract.job.status}`,
    )
    report(
      'POST generate-job 的 count 越界被拦（400，不调 LLM）',
      contract.badStatus === 400,
      `status=${contract.badStatus}`,
    )
  }

  await ctx.close()
}

// ---------- 阶段 B：canned 数据验证产物区 ----------
const QUIZ_CHOICE = {
  id: 'q-choice-1',
  question: 'LR(1) 与 SLR(1) 的核心区别是什么？',
  difficulty: 'medium',
  quiz_type: 'past_exam_quiz',
  options: ['向前看符集合不同', '状态数不同', '没有区别'],
}
const QUIZ_FILL = {
  id: 'q-fill-1',
  question: '写出消除左递归的通用形式',
  difficulty: 'hard',
  quiz_type: 'material_quiz',
  options: null,
}
const QUIZ_CHOICE_2 = {
  id: 'q-choice-2',
  question: '正则表达式与 DFA 等价转换的步骤？',
  difficulty: 'easy',
  quiz_type: 'material_quiz',
  options: ['先构造 NFA，再子集构造', '直接最小化 DFA'],
}
const QUIZ_NEW = {
  id: 'q-new-1',
  question: '两阶段锁协议（2PL）为什么能保证可串行化？',
  difficulty: 'hard',
  quiz_type: 'past_exam_quiz',
  options: null,
}

function pageOf(items) {
  return { quizzes: items, pagination: { total: items.length, limit: 50, offset: 0 } }
}

/** 可改的路由状态：不同阶段只改这里，不用反复 unroute/route */
const state = {
  list: pageOf([QUIZ_CHOICE, QUIZ_FILL, QUIZ_CHOICE_2]),
  listStatus: 200,
  listError: '题目服务暂时不可用',
  jobPolls: 0,
}

const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } })
const page = await ctx.newPage()
const sink = {
  consoleErrors: [],
  pageErrors: [],
  expectedErrors: [],
  allowExpectedResourceError: false,
}
watch(page, sink)

await proxyApiToBackend(page)

// 注意注册顺序：后注册的先匹配，所以具体接口放在代理之后
await page.route(isQuizList, async (route) => {
  if (state.listStatus !== 200) {
    await route.fulfill({
      status: state.listStatus,
      contentType: 'application/json',
      body: JSON.stringify({ message: state.listError, code: state.listStatus }),
    })
    return
  }
  await route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify(state.list),
  })
})

await page.route(isCreateJob, async (route) => {
  if (route.request().method() !== 'POST') {
    await route.continue()
    return
  }
  await route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({
      job_id: 'job-e2e',
      status: 'pending',
      created_at: new Date().toISOString(),
    }),
  })
})

await page.route(isJobStatus, async (route) => {
  state.jobPolls += 1
  const first = state.jobPolls === 1
  if (!first) {
    // 完成后列表要刷新出新题：模拟新题已落库
    state.list = pageOf([...state.list.quizzes, QUIZ_NEW])
  }
  await route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({
      job_id: 'job-e2e',
      status: first ? 'in_progress' : 'completed',
      progress: first
        ? { total: 3, completed: 1, failed: 0 }
        : { total: 3, completed: 3, failed: 0 },
      quizzes: first ? [] : [QUIZ_NEW],
      created_at: new Date().toISOString(),
      completed_at: first ? null : new Date().toISOString(),
    }),
  })
})

await page.route(isSubmit, async (route) => {
  const body = route.request().postDataJSON()
  await route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({
      is_correct: body?.user_answer === QUIZ_CHOICE.options[0],
      correct_answer: QUIZ_CHOICE.options[0],
      user_answer: body?.user_answer ?? '',
      attempt_number: 2,
      quiz: { ...QUIZ_CHOICE, type: QUIZ_CHOICE.quiz_type },
    }),
  })
})

// 落地同源，再写 token：真实后端发的 token，所以 /api/notebooks 也真能用
await page.goto(`${BASE}/`, { waitUntil: 'domcontentloaded' })
await page.evaluate((t) => {
  localStorage.setItem('access_token', t)
  localStorage.setItem('refresh_token', t)
  localStorage.setItem('username', 'artverify')
  localStorage.removeItem('notebook_active_id')
}, realToken ?? 'dummy-token-for-render')

await page.goto(`${BASE}/`, { waitUntil: 'networkidle' })
await page.waitForSelector('button.artifact-rail__item', { timeout: 15000 })
await page.waitForTimeout(600)
await page.screenshot({ path: `${SHOT_DIR}/01-list.png`, fullPage: true })

// --- 路径 1：真实列表 ---
const items = await page.locator('button.artifact-rail__item').count()
report('产物区渲染出 3 条真实题目', items === 3, `got=${items}`)

const firstText = (await page.locator('button.artifact-rail__item').first().innerText()).replace(/\s+/g, ' ')
report(
  '条目带题干摘要 / 类型 / 难度',
  firstText.includes('LR(1)') && firstText.includes('试卷题') && firstText.includes('中等'),
  firstText,
)

const locked = page.locator('.artifact-rail__item--locked')
report(
  '视频占位仍在且不可点',
  (await locked.count()) === 1 &&
    (await locked.getAttribute('aria-disabled')) === 'true' &&
    (await locked.innerText()).includes('占位'),
)

// --- 路径 2：做题 ---
await page.locator('button.artifact-rail__item').first().click()
await page.waitForSelector('.quiz-answer', { timeout: 5000 })
await page.waitForTimeout(300)
await page.screenshot({ path: `${SHOT_DIR}/02-answer-open.png`, fullPage: true })

const questionText = await page.locator('.quiz-answer__question').innerText()
report('做题弹层显示题干', questionText.includes('LR(1)'), questionText.slice(0, 40))

const optionCount = await page.locator('.quiz-answer__option').count()
report('选择题渲染 3 个选项按钮', optionCount === 3, `got=${optionCount}`)

await page.locator('.quiz-answer__option').first().click()
const submitDisabled = await page.locator('.quiz-answer__submit').isDisabled()
report('选中选项后提交按钮可用', submitDisabled === false)

await page.locator('.quiz-answer__submit').click()
await page.waitForSelector('.quiz-answer__verdict', { timeout: 8000 })
await page.waitForTimeout(300)
await page.screenshot({ path: `${SHOT_DIR}/03-answer-result.png`, fullPage: true })

const verdict = await page.locator('.quiz-answer__verdict').innerText()
const facts = (await page.locator('.quiz-answer__facts').innerText()).replace(/\s+/g, ' ')
report('显示对错', verdict.includes('答对了'), verdict)
report(
  '显示标准答案 / 我的答案 / 第几次',
  facts.includes('向前看符集合不同') && facts.includes('第 2 次'),
  facts,
)
await page.locator('.quiz-answer__button--primary').click()
await page.waitForTimeout(200)
report('关闭后弹层消失', (await page.locator('.quiz-answer').count()) === 0)

// --- 路径 3：生成进度 ---
await page.locator('.artifact-rail__head .artifact-rail__generate').click()
await page.waitForSelector('.quiz-generate', { timeout: 5000 })
await page.locator('.quiz-generate__count').fill('3')
await page.locator('.quiz-generate__difficulty', { hasText: '困难' }).click()
await page.waitForTimeout(200)
await page.screenshot({ path: `${SHOT_DIR}/04-generate-form.png`, fullPage: true })

await page.locator('.quiz-generate__confirm').click()
await page.waitForSelector('.artifact-rail__job', { timeout: 5000 })
// POST 返回之前显示的是「正在创建生成任务…」，要等它换成真实进度
await page.waitForFunction(
  () => document.querySelector('.artifact-rail__job-line')?.textContent?.includes('0/3'),
  undefined,
  { timeout: 5000 },
)
const startLine = (await page.locator('.artifact-rail__job-line').innerText()).replace(/\s+/g, ' ')
report('确认后进入生成进度（0/3）', startLine.includes('0/3'), startLine)

await page.waitForFunction(
  () => document.querySelector('.artifact-rail__job-line')?.textContent?.includes('1/3'),
  undefined,
  { timeout: 10000 },
)
await page.screenshot({ path: `${SHOT_DIR}/05-generate-progress.png`, fullPage: true })
report('轮询推进到 1/3', true)

await page.waitForFunction(
  () => document.querySelector('.artifact-rail__job-line')?.textContent?.includes('生成完成'),
  undefined,
  { timeout: 15000 },
)
await page.waitForTimeout(800)
await page.screenshot({ path: `${SHOT_DIR}/06-generate-completed.png`, fullPage: true })

const doneLine = (await page.locator('.artifact-rail__job-line').innerText()).replace(/\s+/g, ' ')
report('完成态显示 3/3', doneLine.includes('3/3'), doneLine)

const afterItems = await page.locator('button.artifact-rail__item').count()
report('完成后列表自动刷新（3 → 4 条）', afterItems === 4, `got=${afterItems}`)

const pollCount = state.jobPolls
await page.waitForTimeout(4500)
report('任务结束后不再轮询', state.jobPolls === pollCount, `polls=${state.jobPolls} → ${pollCount}`)

// --- 路径 4：空态 ---
state.list = pageOf([])
await page.reload({ waitUntil: 'networkidle' })
await page.waitForSelector('.artifact-rail__empty', { timeout: 15000 })
await page.waitForTimeout(400)
await page.screenshot({ path: `${SHOT_DIR}/07-empty.png`, fullPage: true })

const emptyText = (await page.locator('.artifact-rail__empty').innerText()).replace(/\s+/g, ' ')
report('空态有文案与「生成题目」按钮', emptyText.includes('还没有题目') && emptyText.includes('生成题目'), emptyText)
report('空态没有残留题目条目', (await page.locator('button.artifact-rail__item').count()) === 0)

// --- 路径 5：失败态 ---
// 这一段故意让 GET /api/quizzes 返回 500，浏览器会记一条资源加载失败，先放行它
state.listStatus = 500
sink.allowExpectedResourceError = true
await page.reload({ waitUntil: 'networkidle' })
await page.waitForSelector('.artifact-rail__error', { timeout: 15000 })
await page.waitForTimeout(400)
await page.screenshot({ path: `${SHOT_DIR}/08-error.png`, fullPage: true })

const errorText = (await page.locator('.artifact-rail__error').first().innerText()).replace(/\s+/g, ' ')
report('列表失败时给出原因与重试', errorText.includes(state.listError) && errorText.includes('重试'), errorText)

// 恢复后重试能自愈
state.listStatus = 200
state.list = pageOf([QUIZ_CHOICE])
sink.allowExpectedResourceError = false
await page.locator('.artifact-rail__error .artifact-rail__link').first().click()
await page.waitForSelector('button.artifact-rail__item', { timeout: 8000 })
await page.waitForTimeout(300)
await page.screenshot({ path: `${SHOT_DIR}/09-retry.png`, fullPage: true })
report('重试后题目回来', (await page.locator('button.artifact-rail__item').count()) === 1)

// ---------- 收尾：控制台必须干净 ----------
report('页面无 pageerror', sink.pageErrors.length === 0, sink.pageErrors.join(' | '))
report('页面无 console error', sink.consoleErrors.length === 0, [...new Set(sink.consoleErrors)].slice(0, 3).join(' | '))

console.log('\n--- console errors ---')
console.log(sink.consoleErrors.length ? [...new Set(sink.consoleErrors)].join('\n') : '(none)')
console.log('--- 有意放行的控制台日志（失败态用例自造的 500）---')
console.log(sink.expectedErrors.length ? [...new Set(sink.expectedErrors)].join('\n') : '(none)')
console.log('--- page errors ---')
console.log(sink.pageErrors.length ? sink.pageErrors.join('\n') : '(none)')
console.log(`\n截图目录：${SHOT_DIR}`)
console.log(failures === 0 ? '\n结果：全部通过' : `\n结果：${failures} 项失败`)

await browser.close()
