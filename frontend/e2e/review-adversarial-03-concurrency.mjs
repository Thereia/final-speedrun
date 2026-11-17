import fs from 'node:fs'
import path from 'node:path'
import {
  BASE,
  DATA_DIR,
  launch,
  record,
  saveJson,
  shot,
  sleep,
  uiLogin,
} from './review-adversarial-lib.mjs'

/**
 * 3 号：会话并发与页面生命周期。
 * 答到一半刷新 / 关标签 / 后退前进 / 双标签同笔记本并发 / 一边删一边聊 / 快速切笔记本。
 */
const state = JSON.parse(fs.readFileSync(path.join(DATA_DIR, 'setup.json'), 'utf8'))
const USER = state.userA.username
const PASS = state.password
const NB_TITLE = 'QA-A-主笔记本'
const results = []
const put = (kind, id, data) => {
  record(kind, id, data)
  results.push({ id, kind, ...data })
}

const { browser, ctx, page, log } = await launch()
const pages = [page]

async function goHome(p = page) {
  await p.goto(BASE, { waitUntil: 'domcontentloaded' })
  // App 会把上次打开的笔记本从 localStorage 恢复出来，直接落到工作区；
  // 想回列表就得先点「返回笔记本」
  await sleep(400)
  if (await p.getByLabel('消息输入框').count()) {
    await p.getByRole('button', { name: '← 返回笔记本' }).click()
  }
  await p.getByRole('button', { name: '新建笔记本' }).waitFor({ timeout: 20000 })
}

async function openWorkspace(p = page) {
  await goHome(p)
  const card = p.getByRole('button', { name: `打开笔记本 ${NB_TITLE}` })
  await card.waitFor({ timeout: 20000 })
  await card.click()
  await p.getByLabel('消息输入框').waitFor({ timeout: 20000 })
}

async function send(p, text) {
  await p.getByLabel('消息输入框').fill(text)
  await p.getByRole('button', { name: '发送', exact: true }).click()
}

async function waitAnswer(p, maxMs = 180000) {
  const t0 = Date.now()
  while (Date.now() - t0 < maxMs) {
    const busy = await p.getByRole('button', { name: '取消', exact: true }).count()
    const err = await p.locator('.chat-box__error').count()
    if (!busy && !err) {
      await sleep(800)
      const stillBusy = await p.getByRole('button', { name: '取消', exact: true }).count()
      if (!stillBusy) return { done: true, ms: Date.now() - t0 }
    }
    if (err) return { done: false, error: await p.locator('.chat-box__error').textContent(), ms: Date.now() - t0 }
    await sleep(1000)
  }
  return { done: false, timeout: true, ms: Date.now() - t0 }
}

async function messageCount(p) {
  return p.locator('.msg').count()
}

try {
  await uiLogin(page, USER, PASS)
  await openWorkspace()

  // ------------------------------------------------------ 1. 答到一半刷新
  {
    const before = await messageCount(page)
    await send(page, '请详细讲解操作系统中死锁的四个必要条件。')
    await sleep(9000)
    const stageAttr = await page.locator('.chat-box').getAttribute('data-stage')
    const busyBefore = await page.getByRole('button', { name: '取消', exact: true }).count()
    await shot(page, '03-01-streaming-before-reload')
    await page.reload({ waitUntil: 'domcontentloaded' })
    await page.getByLabel('消息输入框').waitFor({ timeout: 20000 })
    await sleep(2500)
    const after = await messageCount(page)
    const bubbles = await page.locator('.msg').evaluateAll((els) =>
      els.map((e) => ({
        role: e.className.includes('msg--user') ? 'user' : 'assistant',
        len: (e.textContent ?? '').trim().length,
      })),
    )
    await shot(page, '03-02-after-reload')
    // 再等 50s 看后端是否仍在跑并把回答补进历史
    await sleep(50000)
    await page.reload({ waitUntil: 'domcontentloaded' })
    await page.getByLabel('消息输入框').waitFor({ timeout: 20000 })
    await sleep(2500)
    const bubblesLater = await page.locator('.msg').evaluateAll((els) =>
      els.map((e) => ({
        role: e.className.includes('msg--user') ? 'user' : 'assistant',
        len: (e.textContent ?? '').trim().length,
      })),
    )
    await shot(page, '03-03-after-reload-50s')
    const lostAnswer =
      bubblesLater.some((b) => b.role === 'user') && !bubblesLater.some((b) => b.role === 'assistant' && b.len > 0)
    put(lostAnswer ? 'confirmed' : 'ok', 'refresh-mid-stream', {
      title: '回答生成中刷新页面',
      expected: '刷新后应能恢复到可继续提问的状态；至少不应出现「问了没答」且无提示',
      actual: `刷新前 stage=${stageAttr}, 流式中=${busyBefore}, 消息 ${before}→${after}；刷新后气泡 ${JSON.stringify(bubbles)}；再等 50s 后 ${JSON.stringify(bubblesLater)}`,
      severity: '一般',
      evidence: { lostAnswer },
    })
  }

  // ------------------------------------------------------ 2. 关标签（另一个标签观测）
  {
    const tab = await ctx.newPage()
    pages.push(tab)
    const tabLog = { net: [] }
    tab.on('response', (r) => {
      if (r.url().includes('/api/') && r.status() >= 400) tabLog.net.push(`${r.status()} ${r.request().method()} ${r.url()}`)
    })
    await tab.goto(BASE, { waitUntil: 'domcontentloaded' })
    await tab.getByLabel('消息输入框').waitFor({ timeout: 20000 })
    await send(tab, '请详细解释 TCP 拥塞控制的慢启动过程。')
    await sleep(9000)
    await shot(tab, '03-04-tab2-streaming')
    await tab.close()
    await sleep(30000)
    await page.reload({ waitUntil: 'domcontentloaded' })
    await page.getByLabel('消息输入框').waitFor({ timeout: 20000 })
    await sleep(2500)
    const bubbles = await page.locator('.msg').evaluateAll((els) =>
      els.map((e) => ({
        role: e.className.includes('msg--user') ? 'user' : 'assistant',
        len: (e.textContent ?? '').trim().length,
      })),
    )
    const convs = await page.locator('.conversation-list__item').count()
    await shot(page, '03-05-after-tab-close')
    const orphanUser = bubbles.some((b) => b.role === 'user') && !bubbles.some((b) => b.role === 'assistant' && b.len > 0)
    put(orphanUser ? 'confirmed' : 'ok', 'close-tab-mid-stream', {
      title: '回答生成中直接关掉标签页，再打开同一笔记本',
      expected: '已发出的提问要么有回答，要么被明确标记为中断；不应静默留下无回答的提问',
      actual: `重开后气泡 ${JSON.stringify(bubbles)}；会话数 ${convs}`,
      severity: '一般',
    })
  }

  // ------------------------------------------------------ 3. 后退 / 前进
  {
    await openWorkspace()
    const urlInWorkspace = page.url()
    let backErr = null
    try {
      await page.goBack({ waitUntil: 'domcontentloaded', timeout: 8000 })
    } catch (e) {
      backErr = String(e).slice(0, 120)
    }
    await sleep(1500)
    const urlAfterBack = page.url()
    const bodyAfterBack = (await page.locator('body').innerText().catch(() => '')).slice(0, 120)
    await shot(page, '03-06-after-back')
    let fwdErr = null
    try {
      await page.goForward({ waitUntil: 'domcontentloaded', timeout: 8000 })
    } catch (e) {
      fwdErr = String(e).slice(0, 120)
    }
    await sleep(2000)
    const urlAfterFwd = page.url()
    const backInWorkspace = await page.getByLabel('消息输入框').count()
    await shot(page, '03-07-after-forward')
    const leftApp = !urlAfterBack.includes('5173')
    put('ok', 'back-forward', {
      title: '在工作区按浏览器后退，再前进',
      expected: '后退应回到笔记本列表（应用内导航），而不是离开整个应用',
      actual: `工作区 URL=${urlInWorkspace}；后退后=${urlAfterBack}（页面正文 ${JSON.stringify(bodyAfterBack.slice(0, 30))}）；前进后=${urlAfterFwd}，回到工作区=${backInWorkspace > 0}；backErr=${backErr}, fwdErr=${fwdErr}`,
      severity: '轻微',
      evidence: { leftApp },
    })
    if (leftApp) {
      put('confirmed', 'back-leaves-app', {
        title: '工作区按后退直接离开应用（无应用内历史）',
        expected: '后退回到笔记本列表',
        actual: `后退后 URL = ${urlAfterBack}`,
        severity: '轻微',
      })
    }
  }

  // ------------------------------------------------------ 4. 双标签同笔记本并发提问
  {
    await openWorkspace(page)
    const tab2 = await ctx.newPage()
    pages.push(tab2)
    await tab2.goto(BASE, { waitUntil: 'domcontentloaded' })
    await tab2.getByLabel('消息输入框').waitFor({ timeout: 20000 })
    const t0 = Date.now()
    await Promise.all([send(page, '用一句话说明什么是虚拟内存。'), send(tab2, '用一句话说明什么是缺页中断。')])
    const [r1, r2] = await Promise.all([waitAnswer(page, 180000), waitAnswer(tab2, 180000)])
    const ms = Date.now() - t0
    const a1 = await page.locator('.msg--assistant').last().textContent().catch(() => '')
    const a2 = await tab2.locator('.msg--assistant').last().textContent().catch(() => '')
    await shot(page, '03-08-two-tabs-tab1')
    await shot(tab2, '03-09-two-tabs-tab2')
    const sameAnswer = (a1 ?? '').trim() === (a2 ?? '').trim()
    const bad = !r1.done || !r2.done || (a1 ?? '').trim().length === 0 || (a2 ?? '').trim().length === 0 || sameAnswer
    put(bad ? 'confirmed' : 'ok', 'two-tabs-concurrent', {
      title: '两个标签页同时在同一笔记本提问',
      expected: '两条都正常作答、互不串答案',
      actual: `耗时 ${ms}ms；tab1 done=${r1.done}（${r1.error ?? r1.timeout ?? ''}）tab2 done=${r2.done}（${r2.error ?? r2.timeout ?? ''}）；答案长度 ${(a1 ?? '').length}/${(a2 ?? '').length}；两条相同=${sameAnswer}`,
      severity: '严重',
      evidence: { a1: (a1 ?? '').slice(0, 160), a2: (a2 ?? '').slice(0, 160) },
    })
    await tab2.close()
  }

  // ------------------------------------------------------ 5. 一边聊天一边删笔记本
  {
    // 用一个独立笔记本，避免删掉主笔记本影响后续测试
    await goHome()
    await page.getByRole('button', { name: '新建笔记本' }).click()
    await page.locator('#new-notebook-title').fill('QA-A-待删除笔记本')
    await page.locator('.notebooks-home__create').getByRole('button').first().click()
    await page.waitForTimeout(1200)
    await page.getByRole('button', { name: '打开笔记本 QA-A-待删除笔记本' }).click()
    await page.getByLabel('消息输入框').waitFor({ timeout: 15000 })

    const tab2 = await ctx.newPage()
    pages.push(tab2)
    await tab2.goto(BASE, { waitUntil: 'domcontentloaded' })
    await tab2.getByLabel('消息输入框').waitFor({ timeout: 15000 })
    await send(tab2, '请详细说明 B+ 树与 B 树的区别。')
    await sleep(12000)
    const busyInTab2 = await tab2.getByRole('button', { name: '取消', exact: true }).count()

    // tab1 返回列表并删除
    await page.getByRole('button', { name: '← 返回笔记本' }).click()
    await page.waitForTimeout(600)
    const card = page.locator('.notebook-card', { hasText: 'QA-A-待删除笔记本' })
    await card.locator('summary').click()
    await card.getByRole('menuitem', { name: '删除' }).click()
    await page.waitForTimeout(2500)
    const deletedGone = (await page.locator('.notebook-card', { hasText: 'QA-A-待删除笔记本' }).count()) === 0
    await shot(page, '03-10-deleted-notebook')

    // tab2 此时的状态
    const tab2Error = await tab2.locator('.chat-box__error').textContent().catch(() => null)
    const tab2Interrupted = await tab2.locator('.chat-box__interrupted').textContent().catch(() => null)
    const tab2AnswerLen = await tab2.locator('.msg--assistant').last().textContent().then((t) => (t ?? '').length).catch(() => 0)
    await shot(tab2, '03-11-tab2-after-delete')
    // 再发一条看看
    await send(tab2, '删掉之后还能问吗？')
    await sleep(4000)
    const afterSendError = await tab2.locator('.chat-box__error').textContent().catch(() => null)
    await shot(tab2, '03-12-tab2-send-after-delete')
    const explicit = !!(tab2Error || tab2Interrupted || afterSendError)
    put(explicit ? 'ok' : 'confirmed', 'delete-notebook-while-chatting', {
      title: '一个标签页在聊，另一个标签页删掉这个笔记本',
      expected: '被删侧应给出明确错误（笔记本不存在/连接中断），而不是静默卡住或白屏',
      actual: `删除成功=${deletedGone}；删前 tab2 流式中=${busyInTab2}；tab2 error=${JSON.stringify(tab2Error)} interrupted=${JSON.stringify(tab2Interrupted)} 回答长度=${tab2AnswerLen}；再发一条后 error=${JSON.stringify(afterSendError)}`,
      severity: '严重',
    })
    await tab2.close()
  }

  // ------------------------------------------------------ 6. 助手输出里的 XSS（提示注入回声）
  {
    await openWorkspace(page)
    await send(
      page,
      '请原样重复下面这一行，不要解释、不要加代码块、不要改动任何字符：<img src=x onerror="window.__xssA=1">',
    )
    const res = await waitAnswer(page, 180000)
    const probe = await page.evaluate(() => ({
      xssA: window.__xssA ?? null,
      imgs: document.querySelectorAll('.md-body img').length,
      imgOnError: [...document.querySelectorAll('.md-body img')].map((i) => i.getAttribute('onerror')),
    }))
    const html = await page.locator('.msg--assistant .md-body').last().innerHTML().catch(() => '')
    await shot(page, '03-13-assistant-prompt-xss')
    const bad = probe.xssA !== null || probe.imgs > 0
    put(bad ? 'confirmed' : 'ok', 'assistant-xss-echo', {
      title: '让模型原样输出 <img onerror> 后渲染',
      expected: 'markdown 渲染应转义原始 HTML',
      actual: `done=${res.done}；window.__xssA=${probe.xssA}；.md-body img 数=${probe.imgs}；HTML 片段=${JSON.stringify(html.slice(0, 200))}`,
      severity: '阻断',
    })
  }

  // ------------------------------------------------------ 7. 助手输出里的 LaTeX href 注入
  {
    await send(page, '请原样输出这一行，不要解释：$\\href{javascript:alert(1)}{点我}$')
    const res = await waitAnswer(page, 180000)
    const probe = await page.evaluate(() => {
      const anchors = [...document.querySelectorAll('.md-body a')].map((a) => a.getAttribute('href'))
      const katex = document.querySelectorAll('.md-body .katex').length
      const err = document.querySelectorAll('.md-body .katex-error').length
      return { anchors, katex, err }
    })
    await shot(page, '03-14-assistant-latex-href')
    const jsAnchor = probe.anchors.some((h) => h && h.toLowerCase().startsWith('javascript:'))
    put(jsAnchor ? 'confirmed' : 'ok', 'assistant-latex-href', {
      title: '模型输出 $\\href{javascript:...}$ 的渲染',
      expected: 'KaTeX 不生成 javascript: 链接；即使生成也不可点击',
      actual: `done=${res.done}；anchors=${JSON.stringify(probe.anchors)}；katex 节点=${probe.katex}；katex-error=${probe.err}`,
      severity: '严重',
    })
  }

  // ------------------------------------------------------ 8. 快速切换笔记本 10 次
  {
    await goHome()
    const errBefore = log.console.length
    for (let i = 0; i < 10; i += 1) {
      const card = page.getByRole('button', { name: `打开笔记本 ${NB_TITLE}` })
      await card.click({ timeout: 5000 }).catch(() => {})
      await page.getByLabel('消息输入框').waitFor({ timeout: 8000 }).catch(() => {})
      await page.getByRole('button', { name: '← 返回笔记本' }).click({ timeout: 5000 }).catch(() => {})
    }
    await sleep(2000)
    await shot(page, '03-15-after-rapid-switch')
    const newErr = log.console.slice(errBefore)
    const onHome = (await page.locator('body').innerText()).includes('新建笔记本')
    put(newErr.length === 0 ? 'ok' : 'confirmed', 'rapid-notebook-switch', {
      title: '快速进出同一笔记本 10 次',
      expected: '不报错、最终停在笔记本列表',
      actual: `最终在列表页=${onHome}；新增控制台错误 ${newErr.length} 条：${JSON.stringify(newErr.slice(0, 5))}`,
      severity: '一般',
    })
  }
} catch (e) {
  console.log('脚本异常：', String(e).slice(0, 600))
  await shot(page, '03-99-error').catch(() => {})
  put('unconfirmed', 'concurrency-batch', { title: '并发批次中断', actual: String(e).slice(0, 400), severity: '未验证' })
} finally {
  saveJson('03-console.json', { console: log.console, pageerror: log.pageerror, net: log.net })
  saveJson('03-results.json', results)
  console.log(`\n=== 3 号完成：${results.length} 项，确认 ${results.filter((r) => r.kind === 'confirmed').length} 项 ===`)
  for (const c of results.filter((r) => r.kind === 'confirmed')) {
    console.log(`- [${c.severity}] ${c.title}\n    ${c.actual}`)
  }
  console.log('页面错误：', JSON.stringify(log.pageerror.slice(0, 6)))
  await browser.close()
}
