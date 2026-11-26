// R1 回归验证：真浏览器 + 真后端 + 真 LLM（不 mock 任何 API）。
//
// 用法（先起好 8000 后端与 5173 vite）：
//   node e2e/r1-check.mjs
//
// 走的是 vite 的 /api 代理，**不用 page.route**：route 拦截会把 SSE 整段缓冲，
// 那样测出来的「对话首字耗时」是假的。
import { chromium } from 'playwright'
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { spawn } from 'node:child_process'
import path from 'node:path'

const BASE = process.env.BASE ?? 'http://localhost:5173'
const BACKEND_DIR = 'E:/code/final-speedrun/backend'
const PYTHON = path.join(BACKEND_DIR, '.venv/Scripts/python.exe')
const SHOT = 'E:/code/final-speedrun/frontend/e2e/shots/r1-check'
const DATA = path.join(SHOT, '_data')
mkdirSync(DATA, { recursive: true })

const user = `r1chk${Date.now().toString(36).slice(-6)}`
const pwd = 'R1Check12345!'
// 注册时后端会种一个「我的笔记本」（探针实测确认），点「新建笔记本」再建一个「新的笔记本」
const N1 = '我的笔记本'
const N2 = '新的笔记本'
const N2_RENAMED = `R1 改名验证 ${user}`
const ASK_BASELINE = '用一句话说明数据库事务是什么'
const ASK_DURING_GEN = '用一句话说明数据库索引是什么'
const ASK_DURING_GEN_2 = '用一句话说明什么是主键'

const results = []
const notes = []
function record(id, label, ok, detail = '') {
  results.push({ id, label, ok, detail })
  console.log(`${ok ? 'PASS' : 'FAIL'}  [${id}] ${label}${detail ? `  — ${detail}` : ''}`)
  return ok
}
function info(text) {
  notes.push(text)
  console.log(`INFO  ${text}`)
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

/* ---------------- 数据库连接池采样器（证明 LLM 调用不在事务里） ----------------
 * R1 的核心改动是「LLM / GLM 调用不持有数据库事务」。单张套卡时连接池不会被打满，
 * 所以「对话没被卡住」这件事光看耗时区分不了改前改后；能区分的是 pg_stat_activity
 * 里有没有进程长期停在 idle in transaction。采样器每 0.5s 记一次，只读。
 */
function startPoolSampler(pgDsn, seconds) {
  const code = `
import asyncio, json, os, time
import asyncpg

async def main():
    dsn = os.environ["PG_DSN"]
    total = float(os.environ["SECONDS"])
    conn = await asyncpg.connect(dsn)
    t0 = time.time()
    while time.time() - t0 < total:
        row = await conn.fetchrow("""
            SELECT count(*) FILTER (WHERE state = 'idle in transaction') AS iit,
                   count(*) FILTER (WHERE state = 'active') AS act,
                   count(*) AS total
            FROM pg_stat_activity WHERE datname = current_database()
        """)
        print(json.dumps({"t": round(time.time() - t0, 2),
                          "idle_in_tx": row["iit"],
                          "active": row["act"],
                          "total": row["total"]}), flush=True)
        await asyncio.sleep(0.5)
    await conn.close()

asyncio.run(main())
`
  const child = spawn(PYTHON, ['-c', code], {
    cwd: BACKEND_DIR,
    env: { ...process.env, PG_DSN: pgDsn, SECONDS: String(seconds) },
    stdio: ['ignore', 'pipe', 'inherit'],
  })
  const lines = []
  child.stdout.on('data', (buf) => {
    for (const line of String(buf).split('\n')) {
      if (line.trim()) lines.push(line.trim())
    }
  })
  return {
    stop: () =>
      new Promise((resolve) => {
        child.on('close', () => {
          const samples = lines.map((l) => {
            try {
              return JSON.parse(l)
            } catch {
              return null
            }
          }).filter(Boolean)
          writeFileSync(path.join(DATA, 'pool-timeline.jsonl'), samples.map((s) => JSON.stringify(s)).join('\n'), 'utf8')
          resolve(samples)
        })
        child.kill()
      }),
  }
}

/* ---------------------------------- 启动 ---------------------------------- */
const browser = await chromium.launch()
const ctx = await browser.newContext({
  viewport: { width: 1440, height: 900 },
  locale: 'zh-CN',
})
const page = await ctx.newPage()

const pageErrors = []
const consoleErrors = []
const consoleWarnings = []
const apiFailures = []
page.on('pageerror', (e) => pageErrors.push(String(e).slice(0, 400)))
page.on('console', (m) => {
  const text = m.text()
  if (m.type() === 'error') consoleErrors.push(text.slice(0, 400))
  if (m.type() === 'warning') consoleWarnings.push(text.slice(0, 400))
})
page.on('requestfailed', (r) =>
  apiFailures.push(`requestfailed ${r.method()} ${r.url()} ${r.failure()?.errorText}`),
)
page.on('response', (r) => {
  if (new URL(r.url()).pathname.startsWith('/api/') && r.status() >= 400) {
    apiFailures.push(`${r.status()} ${r.request().method()} ${new URL(r.url()).pathname}`)
  }
})

const shot = async (name, opts = {}) => {
  const file = path.join(SHOT, `${name}.png`)
  await page.screenshot({ path: file, ...opts })
  return file
}
const titles = () =>
  page.$$eval('.notebook-list__item .notebook-list__item-title', (els) =>
    els.map((e) => e.textContent.trim()),
  )
// 产物区末尾有一条「2PL 讲解 · 视频脚本」占位行同样带 .artifact-rail__row，
// 所以真卡片一律从 .artifact-rail__items 里取，别用 document 级的 .artifact-rail__row
const railRows = () =>
  page.$$eval('.artifact-rail__items .artifact-rail__row', (els) =>
    els.map((e) => e.innerText.replace(/\n/g, ' | ')),
  )
const generatingTags = () =>
  page.$$eval('.artifact-rail__items .artifact-rail__tag', (els) =>
    els.filter((e) => e.textContent.trim() === '生成中').length,
  )
const token = () => page.evaluate(() => localStorage.getItem('access_token'))

/** 在页面里点发送并等到首个正文 token 渲染出来；同时记下那一刻灰卡还在不在 */
async function sendAndMeasure(question) {
  await page.locator('.input-bar__textarea').fill(question)
  return page.evaluate(async () => {
    const before = document.querySelectorAll('.msg--assistant .md-body').length
    const button = document.querySelector('.input-bar__send')
    const t0 = performance.now()
    button.click()
    while (performance.now() - t0 < 180000) {
      const bodies = document.querySelectorAll('.msg--assistant .md-body')
      const last = bodies[bodies.length - 1]
      if (bodies.length > before && last && last.textContent.trim().length > 0) {
        const stillGenerating = [...document.querySelectorAll('.artifact-rail__tag')].filter(
          (e) => e.textContent.trim() === '生成中',
        ).length
        return { ms: Math.round(performance.now() - t0), stillGenerating }
      }
      await new Promise((r) => setTimeout(r, 20))
    }
    return { ms: -1, stillGenerating: -1 }
  })
}

/** 等一轮对话流式结束：live 提示与光标都消失 */
async function waitStreamDone(timeout = 180000) {
  const deadline = Date.now() + timeout
  while (Date.now() < deadline) {
    const live = await page.locator('.msg__live, .msg__caret').count()
    if (live === 0) return true
    await sleep(300)
  }
  return false
}

/** 打开生成弹层并提交；返回点确认的时刻 */
async function startGeneration({ count, difficultyLabel, sourceLabel }) {
  await page.locator('.artifact-rail__generate').first().click()
  await page.waitForSelector('.quiz-generate__panel')
  await page.locator('.quiz-generate__count').fill(String(count))
  if (difficultyLabel) {
    await page.locator('.quiz-generate__difficulty', { hasText: difficultyLabel }).click()
  }
  if (sourceLabel) {
    await page.locator('.quiz-generate__source', { hasText: sourceLabel }).click()
  }
  await sleep(150)
  const t0 = Date.now()
  await page.locator('.quiz-generate__confirm').click()
  return t0
}

/** 等产物区第一张卡从「生成中」变成终结态；返回 {status, seconds, text}
 *  expectRows：本轮开始时已有几张卡 + 1。少了就继续等，避免把上一套的完成卡
 *  当成这一套的结果（真 LLM 出题可能要几十秒，POST 落地也有一瞬）。
 */
async function waitGenerationDone(t0, { timeout = 240000, expectRows = 1 } = {}) {
  const deadline = Date.now() + timeout
  while (Date.now() < deadline) {
    await sleep(1500)
    const rows = await railRows()
    if (rows.length < expectRows) continue
    if ((await generatingTags()) > 0) continue
    const text = rows[0]
    const failed = /生成失败|失败/.test(text)
    return { status: failed ? 'failed' : 'completed', seconds: Number(((Date.now() - t0) / 1000).toFixed(2)), text }
  }
  return { status: 'timeout', seconds: Number(((Date.now() - t0) / 1000).toFixed(2)), text: '' }
}

async function openDetailOfRow(index) {
  await page.locator('.artifact-rail__items .artifact-rail__item').nth(index).click()
  await page.waitForURL(/\/quiz-sets\//, { timeout: 20000 })
  await sleep(1500)
}

/** 点开侧栏里标题匹配的笔记本（弹层/行内菜单都按行定位，别用全局索引） */
async function openNotebook(title) {
  await page
    .locator('.notebook-list__head')
    .filter({ hasText: title })
    .locator('.notebook-list__item')
    .click()
  await sleep(1800)
}

/* =========================== 1. 注册（真 UI 表单） =========================== */
await page.goto(BASE, { waitUntil: 'domcontentloaded' })
await page.getByRole('tab', { name: '注册' }).click()
await page.locator('.login__form input[type="text"]').fill(user)
await page.locator('.login__form input[type="password"]').fill(pwd)
await page.locator('.login__submit').click()
await page.waitForSelector('.input-bar__textarea', { timeout: 30000 })
await sleep(1500)
await shot('01-registered')
const seededTitles = await titles()
record(
  '1a',
  '注册（真 UI 表单）后进入工作台，且后端种好了默认笔记本',
  (await page.locator('.notebook-list__create').count()) > 0 && seededTitles.includes(N1),
  `user=${user} titles=${JSON.stringify(seededTitles)}`,
)

/* ================= 2. 新建笔记本 N2（真 UI 按钮；排序阶梯第一级） ================= */
await page.locator('.notebook-list__create').click()
await sleep(2000)
const orderAfterSecond = await titles()
record(
  '1b',
  '「新建笔记本」可用，新本排在最前（创建时间倒序）',
  orderAfterSecond.length === 2 && orderAfterSecond[0] === N2 && orderAfterSecond[1] === N1,
  `order=${JSON.stringify(orderAfterSecond)}`,
)
record('5a', '排序阶梯 1/3：新本按创建时间在最前', orderAfterSecond[0] === N2, `order=${JSON.stringify(orderAfterSecond)}`)
await shot('02-two-notebooks')

/* ================= 3. 错误展示：空笔记本按课件出题必须可读 ================= */
await openNotebook(N1)
const beforeErr = await railRows()
await startGeneration({ count: 1, difficultyLabel: '简单', sourceLabel: '课件' })
let alertText = ''
const errDeadline = Date.now() + 20000
while (Date.now() < errDeadline) {
  await sleep(300)
  const alert = page.locator('.artifact-rail__error[role="alert"]')
  if (await alert.count()) {
    alertText = (await alert.first().innerText()).trim()
    break
  }
}
await shot('03-generate-error')
const phantomCards = (await railRows()).length - beforeErr.length
const bodyText = await page.locator('body').innerText()
const stillUsable = await page.locator('.input-bar__textarea').isEditable()
record(
  '4a',
  '空笔记本按「课件」出题：前端给出可读错误（不是白屏/无限转圈）',
  alertText.length > 0 && /课件|失败|不能/.test(alertText) && phantomCards <= 0 && stillUsable,
  `alert=${JSON.stringify(alertText)} 幻影卡=${phantomCards} 页面仍可交互=${stillUsable}`,
)
record(
  '4b',
  '错误态没有留下未捕获异常 / 页面结构完好',
  pageErrors.length === 0 && bodyText.includes('产物') && bodyText.includes('笔记本'),
  `pageerror=${pageErrors.length}`,
)

/* ============ 4. 回到 N1 聊天（基线首字耗时 + 排序阶梯第二级） ============ */
await openNotebook(N1)
const params = await page.evaluate(async () => {
  const r = await fetch('/api/notebooks', { headers: { Authorization: `Bearer ${localStorage.getItem('access_token')}` } })
  return r.ok ? (await r.json()).notebooks.map((n) => ({ id: n.notebook_id, title: n.title, lm: n.last_message_at, up: n.updated_at })) : []
})
const baselineChat = await sendAndMeasure(ASK_BASELINE)
const baselineDone = await waitStreamDone()
await shot('04-chat-baseline')
const baselineAnswerLen = await page.evaluate(() => {
  const bodies = document.querySelectorAll('.msg--assistant .md-body')
  return bodies.length ? bodies[bodies.length - 1].textContent.trim().length : 0
})
record(
  '2a',
  '基线：空闲状态下对话能正常流式输出（首字/整轮）',
  baselineChat.ms > 0 && baselineDone && baselineAnswerLen > 0,
  `首字=${baselineChat.ms}ms 整轮结束=${baselineDone} 回答字数=${baselineAnswerLen}`,
)
info(`基线首字 ${baselineChat.ms}ms（空闲、无出题在飞）`)

/* ================= 6. 排序阶梯第二级：聊过的 N1 升到最前 ================= */
await page.reload({ waitUntil: 'networkidle' })
await sleep(2000)
const orderAfterChat = await titles()
record(
  '5b',
  '聊过天的笔记本排到最前（按最近消息时间）',
  orderAfterChat[0] === N1,
  `order=${JSON.stringify(orderAfterChat)}`,
)
await shot('05-order-after-chat')

/* ================= 7. 排序阶梯第三级：改名后立刻跳到最前 ================= */
const n2Head = page
  .locator('.notebook-list__head')
  .filter({ hasText: N2 })
await n2Head.locator('.notebook-list__trigger').click()
await page.getByRole('menuitem', { name: '重命名' }).click()
await page.locator('.notebook-list__rename').fill(N2_RENAMED)
await page.locator('.notebook-list__rename').press('Enter')
await sleep(2500)
const orderAfterRename = await titles()
record(
  '5c',
  '改名后笔记本跳到列表最前（R1 排序键修复的直接效果）',
  orderAfterRename[0] === N2_RENAMED,
  `order=${JSON.stringify(orderAfterRename)}`,
)
await shot('06-order-after-rename')

/* ============ 8. 第一套出题（真 LLM，1 道 easy）+ 答题 + 刷新 ============ */
await openNotebook(N1)
const gen1Start = await startGeneration({ count: 1, difficultyLabel: '简单', sourceLabel: '试卷' })

let sawGray = false
const grayDeadline = Date.now() + 20000
while (Date.now() < grayDeadline) {
  if ((await generatingTags()) > 0) {
    sawGray = true
    break
  }
  await sleep(300)
}
await shot('07-set1-generating')
record('1c', '点生成后立刻出现「生成中」灰卡（POST 不等 LLM）', sawGray)

const gen1 = await waitGenerationDone(gen1Start)
await shot('08-set1-completed')
record('1d', '灰卡变成完成卡（真 LLM 出题成功）', gen1.status === 'completed', `${gen1.seconds}s · ${gen1.text}`)

const railAfterGen1 = await railRows()
record(
  '1e',
  '完成卡显示题数与难度',
  /题/.test(railAfterGen1[0] ?? '') && /(简单|中等|困难)/.test(railAfterGen1[0] ?? ''),
  railAfterGen1[0] ?? '',
)

await openDetailOfRow(0)
await shot('09-set1-detail')
const set1Url = page.url()
const set1Id = set1Url.split('/quiz-sets/')[1]?.split('?')[0] ?? ''
const set1Question = (await page.locator('.quiz-set-question__text').first().innerText()).trim()
record('1f', '进详情页且题干非空', set1Question.length > 10, `set=${set1Id} q=${set1Question.slice(0, 60)}`)

const optionCount = await page.locator('.quiz-set-question__option').count()
if (optionCount > 0) {
  await page.locator('.quiz-set-question__option').first().click()
} else {
  await page.locator('.quiz-set-question__input').fill('随手写的答案')
}
await page.locator('.quiz-set-question__submit').first().click()
await sleep(2500)
await shot('10-set1-answered')
const answeredText = await page.locator('body').innerText()
record('1g', '提交后显示对错与标准答案', /答对|答错/.test(answeredText) && /标准答案/.test(answeredText))

await page.reload({ waitUntil: 'networkidle' })
await sleep(2000)
await shot('11-set1-reloaded')
const formsAfterReload = await page.locator('.quiz-set-question__form').count()
const resultsAfterReload = await page.locator('.quiz-set-question__result').count()
const reloadedText = await page.locator('body').innerText()
record(
  '1h',
  '刷新后仍是已答状态（表单不再出现，答案仍在）',
  formsAfterReload === 0 && resultsAfterReload > 0 && /答对|答错/.test(reloadedText),
  `form=${formsAfterReload} result=${resultsAfterReload}`,
)

/* ===== 9. 第二套出题（真 LLM，3 道带来更长的在飞窗口）＋ 出题在飞时连续对话 ＋ 跨套查重 ===== */
await page.goto(BASE, { waitUntil: 'networkidle' })
await sleep(2000)
await openNotebook(N1)

const sampler = startPoolSampler(
  readFileSync(path.join(BACKEND_DIR, '.env'), 'utf8')
    .split(/\r?\n/)
    .find((l) => l.startsWith('DATABASE_URL='))
    ?.replace(/^DATABASE_URL=/, '')
    .replace('postgresql+asyncpg://', 'postgresql://') ?? '',
  240,
)

const gen2RowsBefore = (await railRows()).length
const gen2Start = await startGeneration({ count: 3, difficultyLabel: '简单', sourceLabel: '试卷' })

// 先确认灰卡真的出现了（出题确实在飞），再发对话：否则「重叠」只是时序巧合
let gray2At = -1
while (Date.now() - gen2Start < 25000) {
  if ((await generatingTags()) > 0) {
    gray2At = Date.now() - gen2Start
    break
  }
  await sleep(200)
}
await shot('12-set2-generating')
record('2b0', '第二套也立刻出现「生成中」灰卡', gray2At >= 0, `灰卡出现=${gray2At}ms`)

// 出题在飞期间连发两轮对话：只要首字落在出题窗口内、且那一刻灰卡还在，
// 就说明对话没有被出题这条链路卡住
const chatA = await sendAndMeasure(ASK_DURING_GEN)
const chatADone = await waitStreamDone()
await shot('13-set2-generating-with-chat')
const elapsedAfterA = Date.now() - gen2Start
await sleep(Math.max(0, 2500))
const chatB = await sendAndMeasure(ASK_DURING_GEN_2)
const chatBDone = await waitStreamDone()
await shot('14-set2-generating-chat2')
const elapsedAfterB = Date.now() - gen2Start

const gen2 = await waitGenerationDone(gen2Start, { expectRows: gen2RowsBefore + 1, timeout: 300000 })
await shot('15-set2-completed')

const genWindowMs = gen2.seconds * 1000
const chatAOverlap = chatA.ms > 0 && chatA.stillGenerating > 0 && elapsedAfterA < genWindowMs
const chatBOverlap = chatB.ms > 0 && chatB.stillGenerating > 0 && elapsedAfterB < genWindowMs
record(
  '2b',
  '出题在飞时对话仍能流式输出（两轮首字都落在出题窗口内，且那一刻灰卡还在）',
  chatAOverlap && chatBOverlap && chatADone && chatBDone,
  `A: 首字=${chatA.ms}ms 灰卡=${chatA.stillGenerating} 发完已过=${elapsedAfterA}ms | ` +
    `B: 首字=${chatB.ms}ms 灰卡=${chatB.stillGenerating} 发完已过=${elapsedAfterB}ms | 出题总耗时=${genWindowMs}ms`,
)
info(
  `出题在飞（总 ${gen2.seconds}s）期间对话首字：A=${chatA.ms}ms（出题已进行 ${elapsedAfterA}ms）、` +
    `B=${chatB.ms}ms（出题已进行 ${elapsedAfterB}ms）；空闲基线=${baselineChat.ms}ms`,
)

record('3a', '第二套也真是自己出题成功', gen2.status === 'completed', `${gen2.seconds}s · ${gen2.text}`)

const poolSamples = await sampler.stop()
const during = poolSamples.filter((s) => s.t > 0)
const maxIdleTx = during.length ? Math.max(...during.map((s) => s.idle_in_tx)) : -1
writeFileSync(path.join(DATA, 'pool-summary.json'), JSON.stringify({ samples: poolSamples.length, maxIdleTx }, null, 2), 'utf8')
record(
  '2c',
  '出题期间没有进程停在 idle in transaction（LLM 调用不在事务里）',
  maxIdleTx === 0,
  `采样 ${poolSamples.length} 次，idle_in_transaction 峰值=${maxIdleTx}`,
)

// 跨套查重：两套必须各有自己的题，第二套不许拿回第一套的题
const sets = await page.evaluate(async () => {
  const r = await fetch('/api/notebooks', { headers: { Authorization: `Bearer ${localStorage.getItem('access_token')}` } })
  const notebooks = r.ok ? (await r.json()).notebooks : []
  const out = []
  for (const n of notebooks) {
    const resp = await fetch(`/api/quiz-sets?notebook_id=${n.notebook_id}`, {
      headers: { Authorization: `Bearer ${localStorage.getItem('access_token')}` },
    })
    if (!resp.ok) continue
    for (const s of (await resp.json()).quiz_sets) out.push({ id: s.id, title: s.title, status: s.status, generated: s.generated_count, notebook: n.notebook_id })
  }
  return out
})
const detailOf = async (id) =>
  page.evaluate(async (setId) => {
    const r = await fetch(`/api/quiz-sets/${setId}`, {
      headers: { Authorization: `Bearer ${localStorage.getItem('access_token')}` },
    })
    return r.ok ? await r.json() : null
  }, id)

const set1Detail = await detailOf(set1Id)
const set2 = sets.find((s) => s.id !== set1Id)
const set2Detail = set2 ? await detailOf(set2.id) : null
const set1QuizIds = (set1Detail?.quizzes ?? []).map((q) => q.id)
const set2QuizIds = (set2Detail?.quizzes ?? []).map((q) => q.id)
const set2Questions = (set2Detail?.quizzes ?? []).map((q) => q.question)
const set2Question = (set2Questions[0] ?? '').trim()
record(
  '3b',
  '第二套有自己独立的题（跨套不被当成重复、没返回上一套的题）',
  !!set2Detail &&
    set2Detail.quizzes.length === 3 &&
    set2QuizIds.every((id) => !set1QuizIds.includes(id)) &&
    set2QuizIds.length === new Set(set2QuizIds).size,
  `set2=${set2?.id} 题数=${set2QuizIds.length} set1题数=${set1QuizIds.length} 与第一套题干相同=${set2Question === set1Question}`,
)
info(`第一套题干：${set1Question.slice(0, 80)}`)
for (const [i, q] of set2Questions.entries()) info(`第二套第 ${i + 1} 题：${q.slice(0, 80)}`)
await shot('16-two-sets')

/* =========================== 10. 控制台干净度 =========================== */
const realConsoleErrors = consoleErrors.filter((t) => !/Failed to load resource/i.test(t))
writeFileSync(
  path.join(DATA, 'console.json'),
  JSON.stringify({ pageErrors, consoleErrors, consoleWarnings, apiFailures }, null, 2),
  'utf8',
)
record(
  '6a',
  '全程无 pageerror',
  pageErrors.length === 0,
  pageErrors.slice(0, 3).join(' | ') || '0 条',
)
record(
  '6b',
  '全程无 JS 级 console error（「Failed to load resource」这类网络日志单列）',
  realConsoleErrors.length === 0,
  realConsoleErrors.slice(0, 3).join(' | ') || `0 条（另有 ${consoleErrors.length - realConsoleErrors.length} 条网络资源日志）`,
)
info(`console error 总数=${consoleErrors.length}（其中网络资源日志=${consoleErrors.length - realConsoleErrors.length}），warning=${consoleWarnings.length}`)
info(`API 非 2xx 记录=${JSON.stringify(apiFailures.slice(0, 6))}`)
await shot('17-final')

/* =============================== 11. 清理 =============================== */
const cleanup = await page.evaluate(async (password) => {
  const r = await fetch('/api/auth/account', {
    method: 'DELETE',
    headers: {
      Authorization: `Bearer ${localStorage.getItem('access_token')}`,
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({ password }),
  })
  return r.status
}, pwd)
record('7', '测试账号注销（DELETE /api/auth/account）', cleanup === 204, `status=${cleanup}`)

console.log('\n================ 汇总 ================')
console.log(JSON.stringify({ user, results, notes, params }, null, 2))
const failed = results.filter((r) => !r.ok)
writeFileSync(path.join(DATA, 'results.json'), JSON.stringify({ user, results, notes, sets }, null, 2), 'utf8')
console.log(`\n通过 ${results.length - failed.length}/${results.length}`)
console.log(`截图目录：${SHOT}`)
process.exitCode = failed.length === 0 ? 0 : 1
await browser.close()
