// 试题集产物区 + 套卡详情页的浏览器验证（真实 Chromium，全部接口按契约喂数据）
// 用法：BASE_URL=http://localhost:5190 node e2e/quiz-sets-verify.mjs
//
// 为什么不用真后端：后端的新接口在另一个分支并行实现，这一轮前端只按
// docs/quiz-set-design.md §4 的契约对接。所以这里用 page.route 喂契约数据，
// 把「四态卡片 → 点开一套 → 答题 → 返回」这条界面路径完整跑一遍。
//
// 注意：谓词写法必须用 (url) => url.pathname.startsWith('/api/')，不能用 '**/api/**'
// —— glob 会把 Vite 的 /src/api/*.ts 模块一起拦掉，页面直接白屏（AGENTS.md 记过）。
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.env.BASE_URL ?? 'http://localhost:5190'
const SHOT_DIR = 'e2e/shots/quiz-sets'
mkdirSync(SHOT_DIR, { recursive: true })

const NOTEBOOK_ID = 'nb-1'
let failures = 0

function report(label, ok, extra = '') {
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${label}${extra ? '  ' + extra : ''}`)
  if (!ok) {
    failures += 1
    process.exitCode = 1
  }
}

/* ---------- 契约数据（§2.1 实体字段 / §5.1 四类卡片 / §4 接口） ---------- */

function quizSet(patch = {}) {
  return {
    id: 'set-1',
    notebook_id: NOTEBOOK_ID,
    title: '课件自测',
    source: 'material',
    difficulty: 'medium',
    requested_count: 3,
    generated_count: 3,
    failed_count: 0,
    status: 'completed',
    origin: 'generated',
    error_message: null,
    auto_retries_used: 0,
    created_at: '2026-11-25T14:00:00Z',
    started_at: '2026-11-25T14:00:00Z',
    completed_at: '2026-11-25T14:03:00Z',
    ...patch,
  }
}

const SET_PENDING = quizSet({
  id: 'set-pending',
  status: 'pending',
  generated_count: 0,
  completed_at: null,
  started_at: null,
})
const SET_COMPLETED = quizSet({
  id: 'set-completed',
  title: '课件自测 · 正则与 DFA',
  generated_count: 3,
})
const SET_PARTIAL = quizSet({
  id: 'set-partial',
  title: '试卷仿写 · 期末卷',
  source: 'past_exam',
  difficulty: 'hard',
  requested_count: 5,
  generated_count: 3,
  failed_count: 2,
  status: 'partial',
  error_message: '第 4、5 题 LLM 超时',
})
const SET_FAILED = quizSet({
  id: 'set-failed',
  title: '课件自测 · 左递归',
  requested_count: 2,
  generated_count: 0,
  failed_count: 2,
  status: 'failed',
  completed_at: null,
  error_message: '笔记本上没有可用资料',
})

const QUESTIONS = [
  {
    id: 'q-choice-1',
    question: '正则表达式与 DFA 的等价转换有哪几步？',
    difficulty: 'easy',
    options: ['先构造 NFA，再子集构造', '直接最小化 DFA'],
  },
  {
    id: 'q-choice-2',
    question: 'LR(1) 与 SLR(1) 的核心区别是什么？',
    difficulty: 'medium',
    options: ['向前看符集合不同', '状态数不同'],
  },
  {
    id: 'q-fill-1',
    question: '写出消除左递归的通用形式',
    difficulty: 'hard',
    options: null,
  },
]

/** 可改的路由状态：不同阶段只改这里，不用反复 unroute/route */
const state = {
  /** 生成中（pending/running）的套卡还在不在：决定前端要不要继续 2 秒轮询 */
  list: [SET_PENDING, SET_COMPLETED, SET_PARTIAL, SET_FAILED],
  listCalls: 0,
  detailCalls: 0,
  createCalls: 0,
  submitBody: null,
}

/**
 * 「这题答过没有」的唯一数据来源：详情里每题的 latest_attempt。
 *
 * 只有真提交过（state.submitBody 有值）才带它，第一次进页面时是 null——
 * 否则「进来就该是表单」这一步会被假数据带偏。
 */
function latestAttemptOf(index) {
  if (index !== 0 || !state.submitBody) {
    return null
  }
  const answer = state.submitBody.user_answer ?? ''
  const correct = QUESTIONS[0].options[0]
  return {
    user_answer: answer,
    correct_answer: correct,
    is_correct: answer === correct,
    attempt_number: 2,
    created_at: '2026-11-25T14:05:00Z',
  }
}

function detailOf() {
  state.detailCalls += 1
  const answered = state.detailCalls > 1
  return {
    ...SET_COMPLETED,
    quizzes: QUESTIONS.map((question, index) => ({
      ...question,
      latest_attempt: latestAttemptOf(index),
    })),
    stats: answered
      ? { total: 3, attempted: 1, correct: 1, accuracy: 1 }
      : { total: 3, attempted: 0, correct: 0, accuracy: 0 },
  }
}

/* ---------- 路由 ---------- */

const isApi = (url) => url.pathname.startsWith('/api/')
const isNotebooks = (url) => url.pathname === '/api/notebooks'
const isNotebookDetail = (url) => url.pathname === `/api/notebooks/${NOTEBOOK_ID}`
const isMessages = (url) => url.pathname === `/api/notebooks/${NOTEBOOK_ID}/messages`
const isSetList = (url) => url.pathname === '/api/quiz-sets'
const isSetDetail = (url) => /^\/api\/quiz-sets\/[^/]+$/.test(url.pathname)
const isSubmit = (url) => /^\/api\/notebooks\/[^/]+\/quizzes\/[^/]+\/submit$/.test(url.pathname)

const browser = await chromium.launch()
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } })
const page = await ctx.newPage()

const sink = { consoleErrors: [], pageErrors: [], failedUrls: [], unexpected: [] }
page.on('console', (m) => {
  if (m.type() === 'error') sink.consoleErrors.push(m.text())
})
page.on('pageerror', (e) =>
  sink.pageErrors.push(e.stack ? e.stack.split('\n').slice(0, 6).join(' <- ') : String(e)),
)
page.on('response', (r) => {
  if (r.status() >= 400) sink.failedUrls.push(`${r.status()} ${r.url()}`)
})

// 兜底：任何没被下面具体 handler 覆盖的 /api/ 请求都记下来，最后一起报（说明契约漏了一条）
await page.route(isApi, async (route) => {
  const url = new URL(route.request().url())
  sink.unexpected.push(`${route.request().method()} ${url.pathname}`)
  await route.fulfill({ status: 200, contentType: 'application/json', body: '{}' })
})

await page.route(isNotebooks, (route) =>
  route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({
      notebooks: [
        {
          notebook_id: NOTEBOOK_ID,
          title: '编译原理复习',
          created_at: '2026-11-25T10:00:00Z',
          updated_at: '2026-11-25T14:00:00Z',
          last_message_at: null,
          file_count: 0,
          message_count: 0,
          is_pinned: false,
          is_archived: false,
        },
      ],
    }),
  }),
)

await page.route(isNotebookDetail, (route) =>
  route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({
      notebook_id: NOTEBOOK_ID,
      title: '编译原理复习',
      created_at: '2026-11-25T10:00:00Z',
      files: [],
    }),
  }),
)

await page.route(isMessages, (route) =>
  route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({ messages: [] }),
  }),
)

await page.route(isSetList, async (route) => {
  if (route.request().method() === 'POST') {
    state.createCalls += 1
    await route.fulfill({
      status: 201,
      contentType: 'application/json',
      body: JSON.stringify(
        quizSet({
          id: 'set-new',
          title: '',
          source: 'past_exam',
          difficulty: 'hard',
          requested_count: 4,
          generated_count: 0,
          status: 'pending',
          started_at: null,
          completed_at: null,
        }),
      ),
    })
    return
  }
  state.listCalls += 1
  await route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({ quiz_sets: state.list }),
  })
})

await page.route(isSetDetail, (route) =>
  route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify(detailOf()),
  }),
)

await page.route(isSubmit, async (route) => {
  state.submitBody = route.request().postDataJSON()
  const answer = state.submitBody?.user_answer ?? ''
  await route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({
      is_correct: answer === QUESTIONS[0].options[0],
      correct_answer: QUESTIONS[0].options[0],
      user_answer: answer,
      attempt_number: 2,
      quiz: { ...QUESTIONS[0], type: 'material_quiz' },
    }),
  })
})

/* ---------- 落地：同源 → 写 token → 进工作台 ---------- */

await page.goto(`${BASE}/`, { waitUntil: 'domcontentloaded' })
await page.evaluate(
  ({ notebookId }) => {
    localStorage.setItem('access_token', 'e2e-token')
    localStorage.setItem('refresh_token', 'e2e-token')
    localStorage.setItem('username', 'quizset-se2e')
    localStorage.setItem('notebook_active_id', notebookId)
  },
  { notebookId: NOTEBOOK_ID },
)
await page.goto(`${BASE}/`, { waitUntil: 'networkidle' })
await page.waitForSelector('.artifact-rail__card', { timeout: 15000 })
await page.waitForTimeout(400)

/* ---------- 1. 产物区四态 ---------- */

await page.screenshot({ path: `${SHOT_DIR}/01-rail-four-states.png`, fullPage: true })

const generating = await page.locator('.artifact-rail__card--generating').count()
const completed = await page.locator('.artifact-rail__card--completed').count()
const partial = await page.locator('.artifact-rail__card--partial').count()
const failed = await page.locator('.artifact-rail__card--failed').count()
report('灰卡（pending）1 张', generating === 1, `got=${generating}`)
report('正常卡（completed）1 张', completed === 1, `got=${completed}`)
report('部分失败卡（partial）1 张', partial === 1, `got=${partial}`)
report('失败卡（failed）1 张', failed === 1, `got=${failed}`)

const grayText = (await page.locator('.artifact-rail__card--generating').innerText()).replace(/\s+/g, ' ')
report(
  '灰卡标题占位「正在生成…」+ 已生成 x/y',
  grayText.includes('正在生成') && grayText.includes('已生成 0/3'),
  grayText,
)

const completedText = (
  await page.locator('.artifact-rail__card--completed').innerText()
)
  .replace(/\s+/g, ' ')
  .trim()
report(
  '正常卡是「标题 · N 题 · 难度 · MM-DD HH:mm」（老卡有难度才拼）',
  completedText.includes('正则与 DFA') &&
    completedText.includes('3 题') &&
    completedText.includes('中等') &&
    /\d{2}-\d{2} \d{2}:\d{2}/.test(completedText),
  completedText,
)

const partialText = (await page.locator('.artifact-rail__card--partial').innerText()).replace(/\s+/g, ' ')
report(
  '部分失败卡带「2 道失败」与「补全」',
  partialText.includes('2 道失败') &&
    (await page.locator('.artifact-rail__card--partial [data-action="fill"]').count()) === 1,
  partialText,
)

const failedText = (await page.locator('.artifact-rail__card--failed').innerText()).replace(/\s+/g, ' ')
report(
  '失败卡给原因短句与「重试」',
  failedText.includes('笔记本上没有可用资料') &&
    (await page.locator('.artifact-rail__card--failed [data-action="retry"]').count()) === 1,
  failedText,
)

// 灰卡 / 失败卡的主行也是「不可点」，所以这里按 data-artifact 精确定位视频那一条
const video = page.locator('[data-artifact="video"]')
report(
  '视频占位仍在且不可点',
  (await video.count()) === 1 &&
    (await video.getAttribute('aria-disabled')) === 'true' &&
    (await video.evaluate((node) => node.tagName)) !== 'BUTTON',
)

/* ---------- 2. 有灰卡时 2 秒轮询 ---------- */

const callsBefore = state.listCalls
await page.waitForTimeout(4600)
const polledCalls = state.listCalls - callsBefore
report('有生成中的套卡时按 2 秒轮询列表', polledCalls >= 2, `calls=+${polledCalls}`)

/* ---------- 3. 点开一套 → 详情页 ---------- */

await page.locator('.artifact-rail__card--completed [data-action="open"]').click()
await page.waitForURL(`**/quiz-sets/set-completed`, { timeout: 8000 })
await page.waitForSelector('.quiz-set-question', { timeout: 8000 })
await page.waitForTimeout(300)
await page.screenshot({ path: `${SHOT_DIR}/02-detail.png`, fullPage: true })

report(
  '点开一套进入 /quiz-sets/:id',
  new URL(page.url()).pathname === '/quiz-sets/set-completed',
  page.url(),
)
report(
  '详情页标题来自套卡',
  (await page.locator('.quiz-set-page__title').innerText()).includes('正则与 DFA'),
)

const stats = async () => ({
  total: (await page.locator('[data-stat="total"]').innerText()).trim(),
  attempted: (await page.locator('[data-stat="attempted"]').innerText()).trim(),
  accuracy: (await page.locator('[data-stat="accuracy"]').innerText()).trim(),
})
const before = await stats()
report(
  '统计三格来自 GET /quiz-sets/{id}（3 题 / 已做 0 / 0.0%）',
  before.total === '3' && before.attempted === '0' && before.accuracy === '0.0%',
  JSON.stringify(before),
)
report(
  '题目列表 3 道（两道选择 + 一道填空）',
  (await page.locator('.quiz-set-question').count()) === 3 &&
    (await page.locator('.quiz-set-question__option').count()) === 4 &&
    (await page.locator('.quiz-set-question__input').count()) === 1,
)

/* ---------- 4. 答题：点选项 → 提交 → 显示对错 ---------- */

const firstQuestion = page.locator('.quiz-set-question').first()
await firstQuestion.locator('.quiz-set-question__option').first().click()
await firstQuestion.locator('.quiz-set-question__submit').click()
await page.waitForSelector('.quiz-set-question__verdict', { timeout: 8000 })
await page.waitForTimeout(600)
await page.screenshot({ path: `${SHOT_DIR}/03-answered.png`, fullPage: true })

report(
  '提交走 POST /api/notebooks/{id}/quizzes/{qid}/submit，带选项答案',
  state.submitBody?.user_answer === QUESTIONS[0].options[0],
  JSON.stringify(state.submitBody),
)

const verdict = (await firstQuestion.locator('.quiz-set-question__verdict').innerText()).trim()
const facts = (await firstQuestion.locator('.quiz-set-question__facts').innerText()).replace(/\s+/g, ' ')
report('显示对错', verdict.includes('答对了'), verdict)
report(
  '显示标准答案与第几次',
  facts.includes(QUESTIONS[0].options[0]) && facts.includes('第 2 次'),
  facts,
)

const after = await stats()
report(
  '答完一题后自动刷新统计（已做 1 / 100.0%）',
  after.attempted === '1' && after.accuracy === '100.0%',
  JSON.stringify(after),
)

/* ---------- 4b. 刷新 → 已答的那题仍是已答状态 ---------- */
// 回归：作答结果原来只存在组件内存里，一刷新就回到表单（用户报告的 bug）。
// 现在详情带 latest_attempt，页面必须据此恢复结果面板。

await page.reload({ waitUntil: 'networkidle' })
await page.waitForSelector('.quiz-set-question', { timeout: 10000 })
await page.waitForTimeout(300)
await page.screenshot({ path: `${SHOT_DIR}/04-after-reload.png`, fullPage: true })

const reloaded = page.locator('.quiz-set-question').first()
const reloadedForms = await reloaded.locator('.quiz-set-question__form').count()
report(
  '刷新后已答的题不再出现答题表单',
  reloadedForms === 0,
  `form=${reloadedForms}`,
)
const reloadedVerdict = await reloaded.locator('.quiz-set-question__verdict').innerText().catch(() => '')
const reloadedFacts = (await reloaded.locator('.quiz-set-question__facts').innerText().catch(() => '')).replace(/\s+/g, ' ')
report(
  '刷新后仍显示对错、标准答案与第几次',
  reloadedVerdict.includes('答对了') &&
    reloadedFacts.includes(QUESTIONS[0].options[0]) &&
    reloadedFacts.includes('第 2 次'),
  `${reloadedVerdict} | ${reloadedFacts}`,
)

// 没答过的题刷新后仍是表单：latest_attempt 只该影响答过的那道
const untouchedForms = await page.locator('.quiz-set-question').nth(1).locator('.quiz-set-question__form').count()
report('刷新后没答过的题仍是表单', untouchedForms === 1, `form=${untouchedForms}`)

// 「再答一次」：只清展示状态，回到空表单（次数由后端累加）
const againButtons = await reloaded.locator('.quiz-set-question__again').count()
if (againButtons === 1) {
  // 没有按钮时先别点，让上面的 report 报 FAIL，而不是让脚本崩在半路
  await reloaded.locator('.quiz-set-question__again').click()
}
const formsAfterAgain = await reloaded.locator('.quiz-set-question__form').count()
const resultsAfterAgain = await reloaded.locator('.quiz-set-question__result').count()
report(
  '「再答一次」退回空表单',
  againButtons === 1 && formsAfterAgain === 1 && resultsAfterAgain === 0,
  `again=${againButtons} form=${formsAfterAgain} result=${resultsAfterAgain}`,
)

/* ---------- 5. 返回工作台，产物区还在 ---------- */

await page.locator('.quiz-set-page__back').click()
await page.waitForURL(`${BASE}/`, { timeout: 8000 }).catch(() => {})
await page.waitForSelector('.artifact-rail__card', { timeout: 10000 })
await page.waitForTimeout(400)
await page.screenshot({ path: `${SHOT_DIR}/04-back.png`, fullPage: true })
report(
  '返回工作台后产物区仍在',
  new URL(page.url()).pathname === '/' && (await page.locator('.artifact-rail__card').count()) >= 4,
  page.url(),
)

/* ---------- 6. 生成 → 立刻出现灰卡；全部终结后停轮询 ---------- */

await page.locator('.artifact-rail__head .artifact-rail__generate').click()
await page.waitForSelector('.quiz-generate', { timeout: 5000 })
await page.locator('.quiz-generate__count').fill('4')
// 难度下拉已经删掉（§5），题型是勾选集合（§6）：默认两种都勾
await page.locator('.quiz-generate__source', { hasText: '试卷' }).click()
await page.locator('.quiz-generate__confirm').click()
await page.waitForSelector('.artifact-rail__card[data-set-id="set-new"]', { timeout: 8000 })
await page.waitForTimeout(300)
await page.screenshot({ path: `${SHOT_DIR}/05-generate-gray.png`, fullPage: true })

const newCard = page.locator('.artifact-rail__card[data-set-id="set-new"]')
report(
  '生成后立刻出现灰卡（不等列表刷新）',
  state.createCalls === 1 &&
    (await newCard.getAttribute('class'))?.includes('artifact-rail__card--generating'),
  `createCalls=${state.createCalls}`,
)

// 让「后端」把这张也生成完：列表里不再有 pending/running，轮询应当停下
state.list = [
  // 新卡没有难度（§5.4）：卡片只拼题数与时间，不拼「未标注」
  quizSet({ id: 'set-new', title: '试卷仿写 · 新的一套', source: 'past_exam', difficulty: null, requested_count: 4, generated_count: 4 }),
  SET_COMPLETED,
  SET_PARTIAL,
  SET_FAILED,
]
await page.waitForFunction(
  () => !document.querySelector('.artifact-rail__card--generating'),
  undefined,
  { timeout: 10000 },
)
await page.waitForTimeout(300)
await page.screenshot({ path: `${SHOT_DIR}/06-all-terminal.png`, fullPage: true })

const callsAtTerminal = state.listCalls
await page.waitForTimeout(4600)
report(
  '全部终结后停止轮询',
  state.listCalls === callsAtTerminal,
  `calls=${state.listCalls} (was ${callsAtTerminal})`,
)
report(
  '旧灰卡换成正常卡（列表刷新接管状态）',
  (await page.locator('.artifact-rail__card[data-set-id="set-new"]').getAttribute('class'))?.includes(
    'artifact-rail__card--completed',
  ) === true,
)

/* ---------- 收尾：控制台必须干净 ---------- */

report('没有打到未 mock 的接口', sink.unexpected.length === 0, [...new Set(sink.unexpected)].join(' | '))
report('页面无 pageerror', sink.pageErrors.length === 0, sink.pageErrors.join(' | '))
report(
  '页面无 console error',
  sink.consoleErrors.length === 0,
  [...new Set(sink.consoleErrors)].slice(0, 3).join(' | '),
)

console.log('\n--- console errors ---')
console.log(sink.consoleErrors.length ? [...new Set(sink.consoleErrors)].join('\n') : '(none)')
console.log('--- page errors ---')
console.log(sink.pageErrors.length ? sink.pageErrors.join('\n') : '(none)')
console.log('--- 4xx/5xx 请求 ---')
console.log(sink.failedUrls.length ? [...new Set(sink.failedUrls)].slice(0, 12).join('\n') : '(none)')
console.log('--- 未 mock 的接口 ---')
console.log(sink.unexpected.length ? [...new Set(sink.unexpected)].join('\n') : '(none)')
console.log(`\n截图目录：${SHOT_DIR}`)
console.log(failures === 0 ? '\n结果：全部通过' : `\n结果：${failures} 项失败`)

await browser.close()
