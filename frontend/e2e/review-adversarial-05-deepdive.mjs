import fs from 'node:fs'
import path from 'node:path'
import {
  BASE,
  DATA_DIR,
  call,
  launch,
  record,
  saveJson,
  shot,
  sleep,
  uiLogin,
} from './review-adversarial-lib.mjs'

/**
 * 5 号：深入复现 3/4 号里发现的三处状态问题
 *  a) 中断/取消后留下的「只有提问没有回答」会话，点进去是什么样
 *  b) 笔记本被另一个标签页删掉后，继续提问是否给出可见错误
 *  c) 删光所有文件后提问，回答与引用来源是否自洽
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

async function goHome(p = page) {
  await p.goto(BASE, { waitUntil: 'domcontentloaded' })
  await sleep(400)
  if (await p.getByLabel('消息输入框').count()) {
    await p.getByRole('button', { name: '← 返回笔记本' }).click()
  }
  await p.getByRole('button', { name: '新建笔记本' }).waitFor({ timeout: 20000 })
}

async function openNotebook(p, title) {
  await goHome(p)
  const card = p.getByRole('button', { name: `打开笔记本 ${title}` })
  await card.waitFor({ timeout: 20000 })
  await card.click()
  await p.getByLabel('消息输入框').waitFor({ timeout: 20000 })
}

async function send(p, text) {
  await p.getByLabel('消息输入框').fill(text)
  await p.getByRole('button', { name: '发送', exact: true }).click()
}

async function banners(p) {
  return {
    error: await p.locator('.chat-box__error').textContent().catch(() => null),
    interrupted: await p.locator('.chat-box__interrupted').textContent().catch(() => null),
    cancelled: await p.locator('.chat-box__cancelled').textContent().catch(() => null),
    busy: await p.getByRole('button', { name: '取消', exact: true }).count(),
  }
}

try {
  await uiLogin(page, USER, PASS)
  await openNotebook(page, NB_TITLE)
  await sleep(1500)

  // ---------------------------------------------------------- a) 点开「只有提问没有回答」的会话
  {
    const items = page.locator('.conversation-list__item')
    const texts = await items.allTextContents()
    // 找 message_count=1 的会话（文本里带「1 条」）
    const oneMsg = texts.find((t) => /\b1 条/.test(t)) ?? null
    if (!oneMsg) {
      put('unconfirmed', 'orphan-conversation', {
        title: '点开只有提问没有回答的会话',
        actual: `侧栏没有 1 条消息的会话；现有 ${texts.length} 条：${JSON.stringify(texts.slice(0, 8))}`,
        severity: '未验证',
      })
    } else {
      const target = items.filter({ hasText: oneMsg.slice(0, 20) }).first()
      await target.click()
      await sleep(2500)
      const bubbles = await page.locator('.msg').evaluateAll((els) =>
        els.map((e) => ({
          role: e.className.includes('msg--user') ? 'user' : 'assistant',
          len: (e.textContent ?? '').trim().length,
        })),
      )
      const b = await banners(page)
      await shot(page, '05-01-orphan-conversation')
      put('confirmed', 'orphan-conversation', {
        title: '点开「只有提问没有回答」的历史会话',
        expected: '应提示该次回答已中断/失败，而不是显示一个没有回答的提问',
        actual: `侧栏条目=${JSON.stringify(oneMsg)}；消息=${JSON.stringify(bubbles)}；提示 error=${JSON.stringify(b.error)} interrupted=${JSON.stringify(b.interrupted)} cancelled=${JSON.stringify(b.cancelled)}`,
        severity: '一般',
      })
    }

    // 侧栏里这类会话有多少个（统计 1 条消息的条目）
    const all = await items.allTextContents()
    const oneMsgCount = all.filter((t) => /\b1 条/.test(t)).length
    put(oneMsgCount > 0 ? 'confirmed' : 'ok', 'orphan-conversations-count', {
      title: '中断后残留的「1 条消息」会话是否在侧栏堆积',
      expected: '中断的轮次不应产生用户无法清理的孤立会话',
      actual: `当前笔记本侧栏共 ${all.length} 个会话，其中 1 条消息的 ${oneMsgCount} 个：${JSON.stringify(all.filter((t) => /\b1 条/.test(t)).slice(0, 6))}`,
      severity: '一般',
    })
  }

  // ---------------------------------------------------------- b) 删掉笔记本后继续提问
  {
    const title = 'QA-A-删除冲突2'
    await goHome()
    await page.getByRole('button', { name: '新建笔记本' }).click()
    await page.locator('#new-notebook-title').fill(title)
    await page.locator('.notebooks-home__create').getByRole('button').first().click()
    await page.waitForTimeout(1500)
    await page.getByRole('button', { name: `打开笔记本 ${title}` }).click()
    await page.getByLabel('消息输入框').waitFor({ timeout: 15000 })

    const tab2 = await ctx.newPage()
    const net = []
    tab2.on('response', (r) => {
      if (r.url().includes('/api/')) net.push(`${r.status()} ${r.request().method()} ${r.url().replace(BASE, '')}`)
    })
    tab2.on('requestfailed', (r) => {
      if (r.url().includes('/api/')) net.push(`FAILED ${r.request().method()} ${r.url().replace(BASE, '')}`)
    })
    await tab2.goto(BASE, { waitUntil: 'domcontentloaded' })
    await tab2.getByLabel('消息输入框').waitFor({ timeout: 15000 })
    await send(tab2, '请用三点说明什么是写时复制。')
    await sleep(10000)
    const busyAtDelete = (await banners(tab2)).busy

    // 另一个标签页删掉它
    await page.getByRole('button', { name: '← 返回笔记本' }).click()
    await page.waitForTimeout(800)
    const card = page.locator('.notebook-card', { hasText: title })
    await card.locator('summary').click()
    await card.getByRole('menuitem', { name: '删除' }).click()
    await page.waitForTimeout(2500)
    const gone = (await page.locator('.notebook-card', { hasText: title }).count()) === 0

    // 等 tab2 的流结束（最多 120s）
    const t0 = Date.now()
    while (Date.now() - t0 < 120000) {
      const b = await banners(tab2)
      if (!b.busy) break
      await sleep(1000)
    }
    const afterStream = await banners(tab2)
    const answerLen = await tab2
      .locator('.msg--assistant')
      .last()
      .textContent()
      .then((t) => (t ?? '').trim().length)
      .catch(() => 0)
    await shot(tab2, '05-02-tab2-after-notebook-deleted')
    const saw404 = net.some((l) => l.startsWith('404'))

    // 再发一条
    await send(tab2, '删掉之后再问一句。')
    await sleep(8000)
    const afterRetry = await banners(tab2)
    const draft = await tab2.getByLabel('消息输入框').inputValue()
    const bubblesAfter = await tab2.locator('.msg--user').count()
    await shot(tab2, '05-03-tab2-retry-after-delete')

    const silentFailure = !afterRetry.error && !afterRetry.cancelled && (afterRetry.interrupted || false)
    put(silentFailure ? 'confirmed' : 'ok', 'deleted-notebook-silent-error', {
      title: '笔记本已被删除后，在同一标签页继续提问',
      expected: '明确提示「笔记本不存在」这类失败原因',
      actual: `删除成功=${gone}；删除时流式中=${busyAtDelete}；流结束后 error=${JSON.stringify(afterStream.error)} interrupted=${JSON.stringify(afterStream.interrupted)} 回答长度=${answerLen}；重发后 error=${JSON.stringify(afterRetry.error)} interrupted=${JSON.stringify(afterRetry.interrupted)} 草稿=${JSON.stringify(draft.slice(0, 20))} 用户气泡数=${bubblesAfter}；网络里出现 404=${saw404}`,
      severity: '严重',
      evidence: { net: net.slice(-12) },
    })
    saveJson('05-tab2-net.json', net)
    await tab2.close()
  }

  // ---------------------------------------------------------- c) 删光所有文件之后再提问
  {
    await openNotebook(page, NB_TITLE)
    await sleep(1500)
    let removed = 0
    for (let i = 0; i < 15; i += 1) {
      const items = page.locator('.file-panel__item')
      const n = await items.count()
      if (n === 0) break
      await items.first().getByRole('button').click()
      await page.waitForTimeout(1200)
      removed += 1
    }
    const left = await page.locator('.file-panel__item').count()
    await shot(page, '05-04-all-files-removed')
    await send(page, '这个笔记本现在有几个文件？请只回答数量和你的依据。')
    const t0 = Date.now()
    while (Date.now() - t0 < 150000) {
      const b = await banners(page)
      if (!b.busy) break
      await sleep(1000)
    }
    const b = await banners(page)
    const answer = (await page.locator('.msg--assistant').last().textContent().catch(() => '')) ?? ''
    const sourcesCount = await page.locator('.sources__summary').last().textContent().catch(() => null)
    await shot(page, '05-05-answer-with-no-files')
    const claimsWrong = /没有文件|0 个|零个/.test(answer) === false
    put(!claimsWrong && !b.error ? 'ok' : claimsWrong ? 'confirmed' : 'ok', 'no-files-chat', {
      title: '删光所有文件后提问「现在有几个文件」',
      expected: '回答应与界面一致（0 个文件），不应引用不存在的来源',
      actual: `删除 ${removed} 个后剩余 ${left} 个；error=${JSON.stringify(b.error)}；来源摘要=${JSON.stringify(sourcesCount)}；回答前 200 字=${JSON.stringify(answer.slice(0, 200))}`,
      severity: '一般',
    })
  }

  // ---------------------------------------------------------- d) 会话标题里的 XSS 载荷（标题取自首条消息）
  {
    await send(page, '<img src=x onerror="window.__titleXss=1">')
    // 只要开始就能拿到标题，不必等回答
    await sleep(4000)
    const sidebar = await page.locator('.conversation-list').innerText().catch(() => '')
    const probe = await page.evaluate(() => ({
      xss: window.__titleXss ?? null,
      imgs: document.querySelectorAll('.conversation-list img').length,
    }))
    await shot(page, '05-06-sidebar-title-xss')
    await page.getByRole('button', { name: '取消', exact: true }).click().catch(() => {})
    put(probe.xss === null && probe.imgs === 0 ? 'ok' : 'confirmed', 'sidebar-title-xss', {
      title: '首条消息含 <img onerror> 时会话标题的渲染',
      expected: '标题按纯文本渲染',
      actual: `window.__titleXss=${probe.xss}；侧栏 img=${probe.imgs}；侧栏文本前 120=${JSON.stringify(sidebar.replace(/\s+/g, ' ').slice(0, 120))}`,
      severity: '阻断',
    })
  }

  // ---------------------------------------------------------- e) B 的会话 id 在 A 这里（补齐 1 号里没验的一项）
  {
    const bTok = await call('POST', '/auth/login', {
      body: { username: state.userB.username, password: state.password },
    })
    const bNotebooks = await call('GET', '/notebooks', { token: bTok.json?.access_token })
    const nbB = bNotebooks.json?.notebooks?.[0]?.notebook_id
    const chatB = await call('POST', `/notebooks/${nbB}/chat`, {
      token: bTok.json?.access_token,
      body: { message: '1+1 等于几？', learning_path: 'C' },
      timeoutMs: 120000,
    })
    const convB = chatB.json?.conversation_id
    const nbA = state.notebooks.A
    const useConv = await call('POST', `/notebooks/${nbA}/chat`, {
      token: state.userA.access_token,
      body: { message: 'hi', conversation_id: convB },
      timeoutMs: 12000,
    })
    const readMsgs = await call('GET', `/notebooks/${nbA}/conversations/${convB}/messages`, {
      token: state.userA.access_token,
      timeoutMs: 12000,
    })
    put(useConv.status >= 400 && readMsgs.status >= 400 ? 'ok' : 'confirmed', 'cross-conversation', {
      title: 'A 用 B 的 conversation_id 续聊 / 读消息',
      expected: '404',
      actual: `续聊=${useConv.status} ${JSON.stringify((useConv.text ?? '').slice(0, 120))}；读消息=${readMsgs.status} ${JSON.stringify((readMsgs.text ?? '').slice(0, 120))}`,
      severity: '阻断',
      evidence: { convB },
    })
  }
} catch (e) {
  console.log('脚本异常：', String(e).slice(0, 600))
  await shot(page, '05-99-error').catch(() => {})
  put('unconfirmed', 'deep-dive-batch', { title: '批次中断', actual: String(e).slice(0, 400), severity: '未验证' })
} finally {
  saveJson('05-console.json', { console: log.console, pageerror: log.pageerror, net: log.net })
  saveJson('05-results.json', results)
  console.log(`\n=== 5 号完成：${results.length} 项，确认 ${results.filter((r) => r.kind === 'confirmed').length} 项 ===`)
  for (const c of results.filter((r) => r.kind === 'confirmed')) {
    console.log(`- [${c.severity}] ${c.title}\n    ${c.actual}`)
  }
  console.log('页面错误：', JSON.stringify(log.pageerror.slice(0, 6)))
  await browser.close()
}
