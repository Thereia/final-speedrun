// 出题表单「资料多选 / 方向」+ 详情页「本套覆盖的知识点」的浏览器验证
// 用法：BASE_URL=http://localhost:5192 node e2e/quiz-gen-materials-verify.mjs
//
// 为什么全部走契约 mock：后端的新接口（docs/quiz-gen-from-materials.md §2.1）在另一个
// 分支并行实现，这一轮前端只按契约对接。这里用 page.route 喂契约数据，把
// 「打开生成表单 → 取消一份资料 → 填方向 → 提交 → 详情页显示知识点」整条路径跑一遍。
//
// 谓词必须写成 (url) => url.pathname === '...'，不能用 '**/api/**'
// —— glob 会把 Vite 的 /src/api/*.ts 模块一起拦掉，页面直接白屏（AGENTS.md 记过）。
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.env.BASE_URL ?? 'http://localhost:5192'
const SHOT_DIR = 'e2e/shots/quiz-gen-materials'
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

/* ---------- 契约数据 ---------- */

const FILES = [
  {
    file_id: 'f-lex',
    title: 'Chapter 02--词法分析.pdf',
    doc_type: 'pdf',
    category: 'material',
    chunk_count: 18,
    added_at: '2026-11-25T10:00:00Z',
    is_enabled: true,
  },
  {
    file_id: 'f-parse',
    title: 'Chapter 03--语法分析.pdf',
    doc_type: 'pdf',
    category: 'material',
    chunk_count: 24,
    added_at: '2026-11-25T10:00:00Z',
    is_enabled: true,
  },
  {
    // 刚传上来还没切片：列出来但不能选
    file_id: 'f-raw',
    title: '第 5 章 语法制导翻译.pdf',
    doc_type: 'pdf',
    category: 'material',
    chunk_count: 0,
    added_at: '2026-11-25T11:00:00Z',
    is_enabled: true,
  },
]

const KNOWLEDGE_POINTS = [
  { id: 'kp-1', file_id: 'f-parse', page: 3, chapter: '语法分析', point: 'LL(1) 判定条件' },
  { id: 'kp-2', file_id: 'f-parse', page: 7, chapter: '语法分析', point: 'LR(1) 项目集闭包' },
  { id: 'kp-3', file_id: 'f-lex', page: 12, chapter: '词法分析', point: '正规式到 NFA' },
]

/** §2.1 实体（老字段都在，新增只有 source_file_ids） */
function quizSet(patch = {}) {
  return {
    id: 'set-new',
    notebook_id: NOTEBOOK_ID,
    title: '课件自测 · 语法分析',
    source: 'material',
    difficulty: 'medium',
    requested_count: 5,
    generated_count: 3,
    failed_count: 0,
    status: 'completed',
    origin: 'generated',
    error_message: null,
    auto_retries_used: 0,
    created_at: '2026-11-25T14:00:00Z',
    started_at: '2026-11-25T14:00:00Z',
    completed_at: '2026-11-25T14:03:00Z',
    source_file_ids: ['f-lex'],
    ...patch,
  }
}

const QUESTIONS = [
  {
    id: 'q-1',
    question: 'LL(1) 文法的判定条件是什么？',
    difficulty: 'easy',
    options: ['FIRST 集互不相交且不含 ε 冲突', '状态数最少'],
    knowledge_point_id: 'kp-1',
    latest_attempt: null,
  },
  {
    id: 'q-2',
    question: 'LR(1) 项目集闭包怎么求？',
    difficulty: 'medium',
    options: null,
    knowledge_point_id: 'kp-2',
    latest_attempt: null,
  },
  {
    id: 'q-3',
    question: '把正规式 a(b|c)* 转成 NFA 的步骤？',
    difficulty: 'hard',
    options: null,
    // 没挂知识点的题：详情页那行小字不出现
    knowledge_point_id: null,
    latest_attempt: null,
  },
]

const state = {
  /** 建好的套卡（列表接口返回它，卡片才会从灰卡变成可点） */
  sets: [],
  createBodies: [],
  detailCalls: 0,
}

/* ---------- 路由 ---------- */

const isApi = (url) => url.pathname.startsWith('/api/')
const isNotebooks = (url) => url.pathname === '/api/notebooks'
const isNotebookDetail = (url) => url.pathname === `/api/notebooks/${NOTEBOOK_ID}`
const isMessages = (url) => url.pathname === `/api/notebooks/${NOTEBOOK_ID}/messages`
const isSetList = (url) => url.pathname === '/api/quiz-sets'
const isSetDetail = (url) => /^\/api\/quiz-sets\/[^/]+$/.test(url.pathname)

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
          file_count: FILES.length,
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
      files: FILES,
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
    const body = route.request().postDataJSON()
    state.createBodies.push(body)
    state.detailCalls += 1
    const id = `set-new-${state.detailCalls}`
    // 落库即 pending（灰卡）；列表随后把它当已完成返回，卡片就能点开
    state.sets = [quizSet({ id }), ...state.sets]
    await route.fulfill({
      status: 201,
      contentType: 'application/json',
      body: JSON.stringify(
        quizSet({ id, status: 'pending', generated_count: 0, started_at: null, completed_at: null }),
      ),
    })
    return
  }
  await route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({ quiz_sets: state.sets }),
  })
})

await page.route(isSetDetail, (route) =>
  route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({
      ...quizSet({ requested_count: 3, generated_count: 3 }),
      quizzes: QUESTIONS,
      stats: { total: 3, attempted: 0, correct: 0, accuracy: 0 },
      knowledge_points: KNOWLEDGE_POINTS,
    }),
  }),
)

/* ---------- 落地：同源 → 写 token → 进工作台 ---------- */

await page.goto(`${BASE}/`, { waitUntil: 'domcontentloaded' })
await page.evaluate(
  ({ notebookId }) => {
    localStorage.setItem('access_token', 'e2e-token')
    localStorage.setItem('refresh_token', 'e2e-token')
    localStorage.setItem('username', 'quizgen-e2e')
    localStorage.setItem('notebook_active_id', notebookId)
  },
  { notebookId: NOTEBOOK_ID },
)
await page.goto(`${BASE}/`, { waitUntil: 'networkidle' })
await page.waitForSelector('.artifact-rail__empty', { timeout: 15000 })
await page.waitForTimeout(300)
await page.screenshot({ path: `${SHOT_DIR}/01-rail-empty.png`, fullPage: true })

/* ---------- 1. 打开生成表单：资料默认全选 ---------- */

await page.locator('.artifact-rail__head .artifact-rail__generate').click()
await page.waitForSelector('.quiz-generate', { timeout: 5000 })
await page.waitForTimeout(200)
await page.screenshot({ path: `${SHOT_DIR}/02-dialog-default.png`, fullPage: true })

const rows = page.locator('.quiz-generate__file')
report('表单列出本笔记本的 3 份课件', (await rows.count()) === 3, `rows=${await rows.count()}`)

const checkedOf = async (fileId) =>
  page.locator(`.quiz-generate__file-input[data-file-id="${fileId}"]`).isChecked()
report(
  '两份有切片的资料默认勾选',
  (await checkedOf('f-lex')) && (await checkedOf('f-parse')),
  `lex=${await checkedOf('f-lex')} parse=${await checkedOf('f-parse')}`,
)

const rawBox = page.locator('.quiz-generate__file-input[data-file-id="f-raw"]')
report(
  '没有切片的资料禁用并说明原因',
  (await rawBox.isDisabled()) &&
    (await rawBox.isChecked()) === false &&
    (await page.locator('.quiz-generate__file-reason').innerText()).includes('该文件没有切片'),
  `disabled=${await rawBox.isDisabled()} reason=${await page
    .locator('.quiz-generate__file-reason')
    .innerText()}`,
)

/* ---------- 2. 取消一份资料 + 填方向 ---------- */

await page.locator('.quiz-generate__file-input[data-file-id="f-parse"]').click()
await page.locator('.quiz-generate__topic').fill('第 3 章 LR 分析')
await page.waitForTimeout(200)
await page.screenshot({ path: `${SHOT_DIR}/03-dialog-unchecked-topic.png`, fullPage: true })

report(
  '取消勾选后该资料为未选状态',
  (await checkedOf('f-parse')) === false && (await checkedOf('f-lex')) === true,
)

/* ---------- 3. 提交 → 请求体断言 ---------- */

await page.locator('.quiz-generate__confirm').click()
await page.waitForSelector('.artifact-rail__card[data-set-id="set-new-1"]', { timeout: 8000 })
await page.waitForTimeout(300)
await page.screenshot({ path: `${SHOT_DIR}/04-submitted.png`, fullPage: true })

const body = state.createBodies[0] ?? {}
report(
  '请求体带 file_ids = 取消后剩下的那份，topic = 填的方向',
  JSON.stringify(body.file_ids) === JSON.stringify(['f-lex']) && body.topic === '第 3 章 LR 分析',
  JSON.stringify(body),
)
report(
  '请求体字段就是契约那几项（难度已删，题型是允许哪些）',
  JSON.stringify(Object.keys(body).sort()) ===
    JSON.stringify(['file_ids', 'notebook_id', 'quiz_types', 'requested_count', 'source', 'topic']),
  JSON.stringify(Object.keys(body).sort()),
)
report(
  '请求体其余字段按表单填',
  body.notebook_id === NOTEBOOK_ID &&
    body.requested_count === 5 &&
    JSON.stringify(body.quiz_types) === JSON.stringify(['single_choice', 'fill_blank']) &&
    body.source === 'material',
  JSON.stringify(body),
)
report(
  '表单上不再有难度下拉（§5 整条删掉）',
  (await page.locator('.quiz-generate__difficulty').count()) === 0,
)

/* ---------- 4. 全选时省略 file_ids（契约：省略 = 全部可用资料） ---------- */

await page.locator('.artifact-rail__head .artifact-rail__generate').click()
await page.waitForSelector('.quiz-generate', { timeout: 5000 })
await page.waitForTimeout(200)
report(
  '再次打开表单回到默认全选',
  (await checkedOf('f-lex')) && (await checkedOf('f-parse')),
)
report('方向输入框也回到空', (await page.locator('.quiz-generate__topic').inputValue()) === '')
await page.locator('.quiz-generate__confirm').click()
await page.waitForSelector('.artifact-rail__card[data-set-id="set-new-2"]', { timeout: 8000 })
await page.waitForTimeout(200)

const bodyAll = state.createBodies[1] ?? {}
report(
  '全选提交时请求体里没有 file_ids / topic',
  !('file_ids' in bodyAll) && !('topic' in bodyAll),
  JSON.stringify(bodyAll),
)

/* ---------- 5. 点开套卡 → 详情页显示知识点 ---------- */

await page.waitForSelector('.artifact-rail__card[data-set-id="set-new-1"].artifact-rail__card--completed', {
  timeout: 10000,
})
await page.locator('.artifact-rail__card[data-set-id="set-new-1"] [data-action="open"]').click()
await page.waitForURL('**/quiz-sets/set-new-1', { timeout: 8000 })
await page.waitForSelector('[data-block="knowledge-points"]', { timeout: 8000 })
await page.waitForTimeout(300)
await page.screenshot({ path: `${SHOT_DIR}/05-detail-knowledge-points.png`, fullPage: true })

const block = page.locator('[data-block="knowledge-points"]')
const blockText = (await block.innerText()).replace(/\s+/g, ' ')
report(
  '知识点块按章节分组：语法分析 2 个 + 词法分析 1 个',
  (await page.locator('.quiz-set-page__kp-group').count()) === 2 &&
    (await page.locator('[data-chapter="语法分析"] .quiz-set-page__kp-point').count()) === 2 &&
    (await page.locator('[data-chapter="词法分析"] .quiz-set-page__kp-point').count()) === 1,
  blockText,
)
report(
  '短语来自返回的 point 字段',
  blockText.includes('LL(1) 判定条件') &&
    blockText.includes('LR(1) 项目集闭包') &&
    blockText.includes('正规式到 NFA'),
  blockText,
)
report(
  '不显示页码角标（知识点的 page 字段不上屏）',
  !blockText.includes('页') && !/第 ?\d+ ?页/.test(blockText),
  blockText,
)

const kpLabels = await page.locator('.quiz-set-question__kp').allInnerTexts()
report(
  '挂了知识点的两道题各带短语，没挂的第三题不带',
  JSON.stringify(kpLabels.map((text) => text.trim())) ===
    JSON.stringify(['LL(1) 判定条件', 'LR(1) 项目集闭包']),
  JSON.stringify(kpLabels),
)

await page.locator('.quiz-set-page__back').click()
await page.waitForSelector('.artifact-rail__card', { timeout: 10000 })
await page.waitForTimeout(300)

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
console.log('--- 捕获的请求体 ---')
console.log(JSON.stringify(state.createBodies, null, 2))
console.log(`\n截图目录：${SHOT_DIR}`)
console.log(failures === 0 ? '\n结果：全部通过' : `\n结果：${failures} 项失败`)

await browser.close()
