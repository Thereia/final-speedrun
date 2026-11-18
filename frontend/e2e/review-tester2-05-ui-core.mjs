/**
 * 05 · 浏览器侧核心流程：D 历史/刷新持久化、E 时间、F 登录态续期、G 流式边界。
 * 一次真实完整问答（30~60s），其余流式请求在首帧后取消，避免无谓等待。
 */
import fs from 'node:fs'
import path from 'node:path'
import {
  BASE,
  call,
  describe,
  guardHealth,
  health,
  launch,
  loadJson,
  login,
  nowLocal,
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

const h0 = await health()
if (h0.status !== 200) {
  record('env', 'ui-core-health', {
    title: '环境不可用，未验证：UI 核心流程前 health 非 200',
    actual: `HTTP ${h0.status} ${h0.text ?? h0.error}`,
  })
  process.exit(2)
}

const { browser, ctx, page, log } = await launch()
let ok = true
try {
  await uiLogin(page, state.userA.username, state.password)
  await shot(page, 'ui-01-home')

  // 打开对话笔记本
  await page.getByRole('button', { name: '打开笔记本 A-对话与时间' }).click()
  await page.getByRole('button', { name: '← 返回笔记本' }).waitFor({ timeout: 15000 })
  await shot(page, 'ui-02-workspace')

  // 清掉旧会话指针，保证第一次提问是新会话
  await page.evaluate((nid) => localStorage.removeItem(`chat_conversation_id:${nid}`), state.notebooks.chat)
  await page.getByRole('button', { name: '新对话' }).first().click()

  const askedAt = nowLocal()
  const question = 'T2MARK-ALPHA-20261118 这个标记是什么？只回答标记本身。'
  await page.getByLabel('消息输入框').fill(question)
  await page.getByRole('button', { name: '发送' }).click()
  await page.locator('.msg--user').last().waitFor({ timeout: 10000 })
  await shot(page, 'ui-03-streaming-0s')

  // 等完整回答：发送按钮重新出现且 assistant 正文非空
  const t0 = Date.now()
  let done = false
  for (let i = 0; i < 150; i += 1) {
    const sendVisible = await page.getByRole('button', { name: '发送' }).isVisible().catch(() => false)
    const text = (await page.locator('.msg--assistant .md-body').last().innerText().catch(() => '')) || ''
    if (sendVisible && text.trim().length > 0) {
      done = true
      break
    }
    await sleep(1000)
  }
  const answerMs = Date.now() - t0
  const finishedAt = nowLocal()
  await shot(page, 'ui-04-answer')

  const userTimeText = (await page.locator('.msg--user .msg__time').last().innerText().catch(() => '')).trim()
  const assistantText = (await page.locator('.msg--assistant .md-body').last().innerText().catch(() => '')).trim()
  const assistantTimeText = (await page.locator('.msg--assistant .msg__time').last().innerText().catch(() => '')).trim()
  const sourceCount = await page.locator('.msg--assistant .source-list__item, .msg--assistant details').count().catch(() => 0)

  record(done ? 'ok' : 'confirmed', 'D-full-answer', {
    title: '浏览器里完成一次真实问答',
    expected: '30~150s 内出完整回答',
    actual: `${answerMs}ms；回答前 80 字：${assistantText.slice(0, 80)}`,
    severity: done ? 'N/A' : '严重',
  })

  // 本轮流程 + 时间（E）
  const trace = page.locator('.msg--assistant .msg__trace').last()
  const traceVisible = await trace.isVisible().catch(() => false)
  let stages = []
  if (traceVisible) {
    await trace.locator('summary').click()
    stages = await trace.locator('.msg__trace-stages li').allInnerTexts().catch(() => [])
    await shot(page, 'ui-05-trace-expanded')
  }
  const traceSummary = traceVisible
    ? (await trace.locator('.msg__trace-summary').innerText().catch(() => '')).trim()
    : ''
  const hasDigit = stages.some((s) => /\d/.test(s))
  record(traceVisible && hasDigit ? 'ok' : 'confirmed', 'D-trace', {
    title: '新回答的「本轮流程」可见，且阶段文案带真实数字',
    expected: '流程框存在；至少一个阶段含数字（如「基于 N 段检索结果」）',
    actual: `visible=${traceVisible} summary=${JSON.stringify(traceSummary)} stages=${JSON.stringify(stages)}`,
    severity: traceVisible && hasDigit ? 'N/A' : '一般',
  })

  // 刷新前的会话列表时间
  const convMetaBefore = await page.locator('.conversation-list__item-meta').first().innerText().catch(() => '')
  record('ok', 'E-ui-times-before', {
    title: '刷新前：用户消息/助手消息/会话列表时间',
    actual: `asked=${askedAt.hhmm} user=${userTimeText} assistant=${assistantTimeText} finished=${finishedAt.hhmm} conv=${convMetaBefore.replace(/\s+/g, ' ')}`,
  })

  // ---------- D/E：刷新页面后恢复 ----------
  await page.reload({ waitUntil: 'domcontentloaded' })
  await page.getByRole('button', { name: '← 返回笔记本' }).waitFor({ timeout: 20000 })
  await sleep(1500)
  const restoredUser = (await page.locator('.msg--user').count().catch(() => 0)) > 0
  const restoredAssistant = (await page.locator('.msg--assistant').count().catch(() => 0)) > 0
  await shot(page, 'ui-06-after-reload')
  record(restoredUser && restoredAssistant ? 'ok' : 'confirmed', 'D-reload-persist', {
    title: '刷新页面后当前会话与消息仍在',
    expected: '用户消息 + 助手消息都恢复',
    actual: `user=${restoredUser} assistant=${restoredAssistant}`,
    severity: restoredUser && restoredAssistant ? 'N/A' : '严重',
  })

  // 点历史会话：列表第一条
  const convButtons = page.locator('.conversation-list__item')
  const convCount = await convButtons.count()
  if (convCount > 0) {
    await convButtons.first().click()
    await sleep(1200)
  }
  await shot(page, 'ui-07-history-opened')
  const histTrace = page.locator('.msg--assistant .msg__trace').last()
  const histTraceVisible = await histTrace.isVisible().catch(() => false)
  let histStages = []
  let histSummary = ''
  if (histTraceVisible) {
    histSummary = (await histTrace.locator('.msg__trace-summary').innerText().catch(() => '')).trim()
    await histTrace.locator('summary').click()
    histStages = await histTrace.locator('.msg__trace-stages li').allInnerTexts().catch(() => [])
  }
  const histHasDigit = histStages.some((s) => /\d/.test(s))
  record(histTraceVisible && histHasDigit ? 'ok' : 'confirmed', 'D-history-trace', {
    title: '从历史会话打开时仍能看到「本轮流程」（带数字）',
    expected: '流程框存在，阶段含数字',
    actual: `visible=${histTraceVisible} summary=${JSON.stringify(histSummary)} stages=${JSON.stringify(histStages)}`,
    severity: histTraceVisible && histHasDigit ? 'N/A' : '严重',
    evidence: { conversationCount: convCount },
  })

  // E：历史消息时间 vs 实际本地时间
  const histUserTime = (await page.locator('.msg--user .msg__time').last().innerText().catch(() => '')).trim()
  const histAssistantTime = (await page.locator('.msg--assistant .msg__time').last().innerText().catch(() => '')).trim()
  const histConvMeta = await page.locator('.conversation-list__item-meta').first().innerText().catch(() => '')
  function minutesOf(text) {
    const m = /(\d{2}):(\d{2})/.exec(text)
    return m ? Number(m[1]) * 60 + Number(m[2]) : null
  }
  const nowMin = Number(finishedAt.hhmm.slice(0, 2)) * 60 + Number(finishedAt.hhmm.slice(3))
  const diffs = [histUserTime, histAssistantTime].map((t) => {
    const v = minutesOf(t)
    return v === null ? null : v - nowMin
  })
  const convM = /(\d{2}):(\d{2})/.exec(histConvMeta)
  const convDiff = convM ? Number(convM[1]) * 60 + Number(convM[2]) - nowMin : null
  const eightHourOff = diffs.some((d) => d !== null && Math.abs(Math.abs(d) - 480) <= 2)
  const within = diffs.every((d) => d !== null && Math.abs(d) <= 5) && convDiff !== null && Math.abs(convDiff) <= 5
  await shot(page, 'ui-08-history-times')
  record(within && !eightHourOff ? 'ok' : 'confirmed', 'E-time-display', {
    title: '历史消息与会话列表时间是否与本地 Asia/Shanghai 一致',
    expected: '与当前本地时间相差 ≤5 分钟；不得出现 8 小时偏差',
    actual: `now=${finishedAt.hhmm} user=${histUserTime} assistant=${histAssistantTime} conv=${histConvMeta.replace(/\s+/g, ' ')} diffMin=${JSON.stringify(diffs)} convDiff=${convDiff}`,
    severity: eightHourOff ? '严重' : within ? 'N/A' : '一般',
    evidence: { now: finishedAt, userTimeText, assistantTimeText, beforeReload: convMetaBefore },
  })

  // 对比刷新前刚发出去时的时间（同一屏）
  record(assistantText.includes('T2MARK-ALPHA-20261118') || assistantText.length > 0 ? 'ok' : 'unconfirmed', 'D-answer-content', {
    title: '完整回答内容（供报告引用）',
    actual: assistantText.slice(0, 500),
  })

  // ---------- F：删掉 access_token、保留 refresh_token，发鉴权请求 ----------
  await page.evaluate(() => {
    localStorage.removeItem('access_token')
  })
  const refreshSeen = { count: 0, statuses: [] }
  const onResp = (res) => {
    if (res.url().includes('/api/auth/refresh')) {
      refreshSeen.count += 1
      refreshSeen.statuses.push(res.status())
    }
  }
  page.on('response', onResp)
  await page.getByLabel('消息输入框').fill('只回答：续期测试')
  await page.getByRole('button', { name: '发送' }).click()
  // 等 refresh 或 stream 打开，最多 20s
  for (let i = 0; i < 40; i += 1) {
    const hasToken = await page.evaluate(() => Boolean(localStorage.getItem('access_token')))
    if (refreshSeen.count > 0 && hasToken) break
    await sleep(500)
  }
  const tokenAfter = await page.evaluate(() => localStorage.getItem('access_token'))
  const stillWorkspace = await page.getByRole('button', { name: '← 返回笔记本' }).isVisible().catch(() => false)
  await shot(page, 'ui-09-after-refresh-token')
  // 取消本轮，别等生成
  await page.getByRole('button', { name: '取消' }).click().catch(() => {})
  await sleep(800)
  page.off('response', onResp)
  record(refreshSeen.count > 0 && tokenAfter && stillWorkspace ? 'ok' : 'confirmed', 'F-auto-refresh', {
    title: '删除 access_token 后发流式请求：自动续期而不是踢回登录页',
    expected: '出现 /api/auth/refresh 且 200；localStorage 写回新 access_token；仍在工作区',
    actual: `refresh=${refreshSeen.count} statuses=${refreshSeen.statuses.join(',')} newToken=${tokenAfter ? 'yes' : 'no'} workspace=${stillWorkspace}`,
    severity: refreshSeen.count > 0 && tokenAfter && stillWorkspace ? 'N/A' : '严重',
    evidence: { refreshSeen, url: page.url(), net: log.net.slice(-8) },
  })

  // 再看 axios 链路（点「← 返回笔记本」触发 GET /notebooks）：同样先删 access
  const refresh2 = { count: 0, statuses: [] }
  const onResp2 = (res) => {
    if (res.url().includes('/api/auth/refresh')) {
      refresh2.count += 1
      refresh2.statuses.push(res.status())
    }
  }
  page.on('response', onResp2)
  await page.evaluate(() => localStorage.removeItem('access_token'))
  await page.getByRole('button', { name: '← 返回笔记本' }).click()
  await sleep(2500)
  const backHome = await page.locator('button.notebooks-home__primary').first().isVisible().catch(() => false)
  const token2 = await page.evaluate(() => localStorage.getItem('access_token'))
  page.off('response', onResp2)
  await shot(page, 'ui-10-axios-refresh')
  record(refresh2.count > 0 && token2 && backHome ? 'ok' : 'confirmed', 'F-axios-refresh', {
    title: ' axios 请求（返回笔记本列表）在 access_token 缺失时自动续期',
    expected: 'refresh 200、回到列表、token 已写回',
    actual: `refresh=${refresh2.count} statuses=${refresh2.statuses.join(',')} token=${token2 ? 'yes' : 'no'} home=${backHome}`,
    severity: refresh2.count > 0 && token2 && backHome ? 'N/A' : '严重',
  })

  // ---------- G：双击 / 连按 Enter ----------
  await page.getByRole('button', { name: '打开笔记本 A-对话与时间' }).click()
  await page.getByRole('button', { name: '← 返回笔记本' }).waitFor({ timeout: 15000 })
  const streamReq = () => log.requests.filter((r) => r.includes('/chat/stream')).length

  // 双击发送
  await page.getByRole('button', { name: '新对话' }).first().click()
  await page.getByLabel('消息输入框').fill('双击测试')
  const beforeDbl = streamReq()
  await page.getByRole('button', { name: '发送' }).click()
  await page.getByRole('button', { name: '发送' }).click({ timeout: 1000 }).catch(() => {})
  await sleep(2500)
  const afterDbl = streamReq()
  const dblCount = afterDbl - beforeDbl
  await page.getByRole('button', { name: '取消' }).click().catch(() => {})
  await sleep(500)
  record(dblCount === 1 ? 'ok' : 'confirmed', 'G-double-click-send', {
    title: '快速点击发送两次',
    expected: '只发 1 个 /chat/stream 请求',
    actual: `请求数=${dblCount}`,
    severity: dblCount === 1 ? 'N/A' : '一般',
  })

  // 连按 Enter 5 次
  await page.getByRole('button', { name: '新对话' }).first().click()
  await page.getByLabel('消息输入框').fill('连按回车测试')
  const beforeEnter = streamReq()
  for (let i = 0; i < 5; i += 1) {
    await page.getByLabel('消息输入框').press('Enter')
    await sleep(120)
  }
  await sleep(2500)
  const enterCount = streamReq() - beforeEnter
  await page.getByRole('button', { name: '取消' }).click().catch(() => {})
  await sleep(500)
  record(enterCount === 1 ? 'ok' : 'confirmed', 'G-enter-five-times', {
    title: '输入框连按 Enter 五次',
    expected: '只发 1 个 /chat/stream 请求',
    actual: `请求数=${enterCount}`,
    severity: enterCount === 1 ? 'N/A' : '一般',
  })

  // ---------- G：生成到一半刷新 ----------
  await page.getByRole('button', { name: '新对话' }).first().click()
  await page.getByLabel('消息输入框').fill('刷新中断测试 T2MARK-ALPHA-20261118')
  await page.getByRole('button', { name: '发送' }).click()
  await page.locator('.chat-box__waiting').waitFor({ timeout: 15000 }).catch(() => {})
  await shot(page, 'ui-11-before-midstream-reload')
  const beforeReloadConv = await page.evaluate((nid) => localStorage.getItem(`chat_conversation_id:${nid}`), state.notebooks.chat)
  await page.reload({ waitUntil: 'domcontentloaded' })
  const hRefresh = await health()
  await page.getByRole('button', { name: '← 返回笔记本' }).waitFor({ timeout: 20000 }).catch(() => {})
  await sleep(1200)
  const afterReloadWaiting = await page.locator('.chat-box__waiting').isVisible().catch(() => false)
  const canSend = await page.getByLabel('消息输入框').isVisible().catch(() => false)
  await shot(page, 'ui-12-after-midstream-reload')
  record(hRefresh.status === 200 && !afterReloadWaiting && canSend ? 'ok' : 'confirmed', 'G-reload-midstream', {
    title: '回答生成到一半刷新页面',
    expected: 'health 200；刷新后不卡在等待态，输入框可用',
    actual: `health=${hRefresh.status} stuckWaiting=${afterReloadWaiting} input=${canSend} url=${page.url()}`,
    severity: hRefresh.status !== 200 ? 'N/A' : afterReloadWaiting || !canSend ? '一般' : 'N/A',
    evidence: { beforeReloadConv, health: hRefresh },
  })

  // ---------- G：关闭标签 ----------
  const page2 = await ctx.newPage()
  await page2.goto(BASE, { waitUntil: 'domcontentloaded' })
  await page2.getByRole('button', { name: '← 返回笔记本' }).waitFor({ timeout: 20000 }).catch(() => {})
  await page2.getByLabel('消息输入框').fill('关闭标签中断测试')
  await page2.getByRole('button', { name: '发送' }).click().catch(() => {})
  await page2.locator('.chat-box__waiting').waitFor({ timeout: 15000 }).catch(() => {})
  await sleep(1500)
  await page2.close()
  await sleep(3000)
  const hClose = await health()
  const page3 = await ctx.newPage()
  await page3.goto(BASE, { waitUntil: 'domcontentloaded' })
  await sleep(1500)
  const page3Ok = await page3.locator('body').isVisible().catch(() => false)
  await page3.screenshot({ path: 'E:/code/final-speedrun/frontend/shots/review-tester2/ui-13-after-tab-close.png' }).catch(() => {})
  await page3.close()
  record(hClose.status === 200 && page3Ok ? 'ok' : 'confirmed', 'G-close-tab', {
    title: '回答生成到一半关闭标签页',
    expected: 'health 200；重新打开页面可用',
    actual: `health=${hClose.status} pageOk=${page3Ok}`,
    severity: hClose.status === 200 ? 'N/A' : '严重',
  })

  // ---------- G：浏览器后退 ----------
  const urlBeforeBack = page.url()
  await page.goBack({ timeout: 5000 }).catch(() => {})
  await sleep(1000)
  const urlAfterBack = page.url()
  const bodyText = (await page.locator('body').innerText().catch(() => '')).slice(0, 200)
  await shot(page, 'ui-14-after-back')
  record('ok', 'G-browser-back', {
    title: '在笔记本工作区按浏览器后退',
    expected: '观察到实际行为（应用无路由）',
    actual: `before=${urlBeforeBack} after=${urlAfterBack} body=${bodyText.replace(/\s+/g, ' ').slice(0, 120)}`,
  })

  // ---------- J-UI：token 全损坏后触发请求 ----------
  await page.evaluate(() => {
    localStorage.setItem('access_token', 'garbage.token.value')
    localStorage.setItem('refresh_token', 'garbage.refresh.value')
  })
  await page.getByRole('button', { name: '← 返回笔记本' }).click().catch(() => {})
  await sleep(3000)
  const loginVisible = await page.getByRole('button', { name: '登录' }).isVisible().catch(() => false)
  const tokenCleared = await page.evaluate(() => !localStorage.getItem('access_token') && !localStorage.getItem('refresh_token'))
  await shot(page, 'ui-15-garbage-token-logout')
  record(loginVisible && tokenCleared ? 'ok' : 'confirmed', 'J-ui-garbage-token', {
    title: 'localStorage token 改成乱码后触发请求',
    expected: '续期失败 → 清理 token → 回到登录页，不白屏',
    actual: `login=${loginVisible} tokenCleared=${tokenCleared} url=${page.url()} body=${(await page.locator('body').innerText().catch(() => '')).replace(/\s+/g, ' ').slice(0, 80)}`,
    severity: loginVisible ? 'N/A' : '严重',
  })

  ok = true
} catch (e) {
  ok = false
  record('unconfirmed', 'ui-core-exception', {
    title: 'UI 核心流程脚本异常（先看 health 再判断）',
    actual: String(e).slice(0, 600),
    evidence: { console: log.console.slice(-10), pageerror: log.pageerror.slice(-10), net: log.net.slice(-10) },
  })
  await shot(page, 'ui-99-exception').catch(() => {})
  const h = await health()
  record(h.status === 200 ? 'unconfirmed' : 'env', 'ui-core-exception-health', {
    title: '脚本异常后的 health',
    actual: `HTTP ${h.status} ${h.text ?? h.error}`,
  })
}

record('ok', 'ui-core-console', {
  title: '浏览器控制台/网络异常汇总（供报告核对）',
  actual: `console=${JSON.stringify(log.console.slice(-12))} pageerror=${JSON.stringify(log.pageerror.slice(-12))} net=${JSON.stringify(log.net.slice(-12))} dialogs=${JSON.stringify(log.dialogs)}`,
})
await browser.close()
console.log('DONE ui core', ok)
