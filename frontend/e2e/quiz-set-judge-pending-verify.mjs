// 套卡详情页：判卷「三态」与轮询的浏览器验证（真实 Chromium + 真实前端 + 真实后端）
//
// 用法：BASE_URL=http://localhost:5173 BACKEND_URL=http://127.0.0.1:8010 \
//       node e2e/quiz-set-judge-pending-verify.mjs
//
// 这一条补 `quiz-history-verify.mjs` 没覆盖的那半：Q5c 改了套卡详情的三态展示与
// 「判卷中」轮询，而那个脚本验的是做题历史页。
//
// 后端是真的（登录、鉴权、错误体都走真接口），只有
// `GET /api/quiz-sets/{id}` 被 route 换成 canned 数据——真实的判卷要调模型（10s，
// 还烧额度），而这里要验的是**界面在 pending → done 之间怎么换**：
//
//   ① 首次返回 pending 的作答 → 面板「正在判卷…」、没有「重判」、不给答案
//   ② 下一轮（2 秒后轮询）返回 done 的作答 → 面板换成结论 + 参考答案
//   ③ 全程没有 pageerror / console error
//
// 截图输出到 frontend/e2e/shots/quiz-judge/
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.env.BASE_URL ?? 'http://localhost:5173'
const BACKEND = process.env.BACKEND_URL ?? 'http://127.0.0.1:8010'
const SHOT_DIR = 'e2e/shots/quiz-judge'
mkdirSync(SHOT_DIR, { recursive: true })

const USER = { username: 'q5cverify', password: 'Quiz12345!' }
const SET_ID = 'q5c-set-demo'
const isApi = (u) => u.pathname.startsWith('/api/')
const isSetDetail = (u) => u.pathname === `/api/quiz-sets/${SET_ID}`

let failures = 0
function report(label, ok, extra = '') {
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${label}${extra ? '  ' + extra : ''}`)
  if (!ok) {
    failures += 1
    process.exitCode = 1
  }
}

/** 详情响应：`attempt` 决定这一轮是「判卷中」还是「判完了」 */
function detailJson(attempt) {
  return {
    id: SET_ID,
    notebook_id: 'q5c-notebook',
    title: '课件自测 · 判卷三态',
    source: 'material',
    difficulty: 'medium',
    requested_count: 1,
    generated_count: 1,
    failed_count: 0,
    status: 'completed',
    origin: 'generated',
    error_message: null,
    auto_retries_used: 0,
    created_at: '2026-11-28T12:00:00Z',
    started_at: '2026-11-28T12:00:00Z',
    completed_at: '2026-11-28T12:01:00Z',
    source_file_ids: [],
    knowledge_points: [],
    quizzes: [
      {
        id: 'q5c-fill',
        question: '进程调度里让平均等待时间最小的算法是？',
        difficulty: 'medium',
        quiz_type: 'fill_blank',
        options: null,
        slot: 0,
        explanation: null,
        latest_attempt: attempt,
        knowledge_point_id: null,
        source_pages: [],
      },
    ],
    stats: attempt.judge_status === 'pending'
      ? { total: 1, attempted: 0, correct: 0, accuracy: 0, judging: 1, unjudged: 0 }
      : { total: 1, attempted: 1, correct: 0, accuracy: 0, judging: 0, unjudged: 0 },
  }
}

const PENDING = {
  user_answer: '短进程优先',
  correct_answer: null,
  is_correct: null,
  judge_status: 'pending',
  judge_verdict: null,
  judge_reason: null,
  stale: false,
  attempt_number: 1,
  created_at: '2026-11-28T12:02:00Z',
}

const DONE = {
  user_answer: '响应时间',
  correct_answer: '短作业优先',
  is_correct: false,
  judge_status: 'done',
  judge_verdict: 'incorrect',
  judge_reason: '答的是响应时间，那是另一个概念',
  stale: false,
  attempt_number: 1,
  created_at: '2026-11-28T12:02:00Z',
}

const browser = await chromium.launch()
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } })
const page = await ctx.newPage()
const sink = { consoleErrors: [], pageErrors: [], failedUrls: [] }
page.on('console', (m) => {
  if (m.type() === 'error') sink.consoleErrors.push(m.text())
})
page.on('pageerror', (e) => sink.pageErrors.push(String(e)))
page.on('response', (r) => {
  if (r.status() >= 400) sink.failedUrls.push(`${r.status()} ${new URL(r.url()).pathname}`)
})

// 真后端：登录、鉴权、其余接口都走它
await page.route(isApi, async (route) => {
  const url = new URL(route.request().url())
  if (isSetDetail(url)) {
    // 第一轮 pending，之后 done：模拟「后台判完，轮询把结论带回来」
    served += 1
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(detailJson(served === 1 ? PENDING : DONE)),
    })
  }
  const res = await route.fetch({ url: BACKEND + url.pathname + url.search })
  route.fulfill({ response: res })
})
let served = 0

await page.goto(`${BASE}/`, { waitUntil: 'domcontentloaded' })
const auth = await page.evaluate(async ({ u, p }) => {
  const post = async (path, body) => {
    const r = await fetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    })
    const json = await r.json().catch(() => null)
    return { status: r.status, json }
  }
  // **先登录再注册**：反过来的话，第二次跑会吃一个 409，浏览器把那条 4xx 记成
  // console error，本用例「页面无 console error」就假红了
  let res = await post('/api/auth/login', { username: u, password: p })
  if (!res.json?.access_token) res = await post('/api/auth/register', { username: u, password: p })
  return res
}, { u: USER.username, p: USER.password })
report('登录拿到 token', !!auth.json?.access_token, `status=${auth.status}`)

await page.evaluate((t) => {
  localStorage.setItem('access_token', t)
  localStorage.setItem('refresh_token', t)
  localStorage.setItem('username', 'q5cverify')
}, auth.json?.access_token ?? 'dummy')

await page.goto(`${BASE}/quiz-sets/${SET_ID}`, { waitUntil: 'networkidle' })
await page.waitForSelector('.quiz-set-question', { timeout: 10000 })

// ---- ① pending：面板说「正在判卷…」，不给答案、不给重判 -------------------
const firstVerdict = (await page.locator('.quiz-set-question__verdict').innerText()).trim()
report('判卷中的结论行是「正在判卷…」', firstVerdict === '正在判卷…', `got=${firstVerdict}`)
const judgingNotice = await page.locator('[data-stat="judging"]').innerText().catch(() => '')
report('统计行说「1 题判卷中」', judgingNotice.includes('1 题判卷中'), `got=${judgingNotice}`)
report('判卷中不给「重判」', (await page.locator('.quiz-set-question__regrade').count()) === 0)
report('判卷中不给「再答一次」', (await page.locator('.quiz-set-question__again').count()) === 0)
const factsPending = await page.locator('.quiz-set-question__facts').innerText()
report('判卷中不显示标准答案', !factsPending.includes('标准答案'), factsPending.replace(/\n/g, ' | '))
await page.screenshot({ path: `${SHOT_DIR}/01-judging.png`, fullPage: true })

// ---- ② 轮询（2s）把 done 带回：面板必须换 ---------------------------------
await page.waitForFunction(
  () => document.querySelector('.quiz-set-question__verdict')?.textContent?.trim() === '✗ 答错了',
  undefined,
  { timeout: 15000 },
)
const secondVerdict = (await page.locator('.quiz-set-question__verdict').innerText()).trim()
report('轮询后面板换成「✗ 答错了」', secondVerdict === '✗ 答错了', `got=${secondVerdict}`)
const factsDone = await page.locator('.quiz-set-question__facts').innerText()
report('判错时显示参考答案', factsDone.includes('短作业优先'), factsDone.replace(/\n/g, ' | '))
const reason = await page.locator('.quiz-set-question__reason').innerText()
report('判卷理由原文照排', reason.includes('响应时间'), reason)
report('判完之后「判卷中」提示消失', (await page.locator('[data-stat="judging"]').count()) === 0)
report('判完之后给出「再答一次」', (await page.locator('.quiz-set-question__again').count()) === 1)
// 轮询真的在跑：至少拉了两次详情
report('轮询至少拉过两次详情', served >= 2, `served=${served}`)
await page.screenshot({ path: `${SHOT_DIR}/02-done.png`, fullPage: true })

report('页面无 pageerror', sink.pageErrors.length === 0, sink.pageErrors.join(' | '))
report('页面无 console error', sink.consoleErrors.length === 0, [...new Set(sink.consoleErrors)].join(' | '))
// 4xx/5xx 单独列出来：console error 只说「Failed to load resource」，没有 URL 就查不出是哪一个
console.log(
  `--- 4xx/5xx 请求 ---\n${sink.failedUrls.length ? [...new Set(sink.failedUrls)].join('\n') : '(none)'}`,
)

console.log(`\n截图目录：${SHOT_DIR}`)
console.log(failures === 0 ? '\n结果：全部通过' : `\n结果：${failures} 项失败`)
await browser.close()
