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
 * 2 号：UI 输入层。
 * 空输入、纯空白、超长、emoji/RTL/零宽、XSS、Markdown 破坏、LaTeX 注入、
 * 双击发送、连按 Enter、回答未完成时再发。
 *
 * 为了不让每项都苦等 60s 的 LLM 回答，非必要项在看到「已发出」后点「取消」。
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

/** 统计打到对话接口的请求，用来判断「点一次到底发了几次」 */
const chatRequests = []
page.on('request', (r) => {
  if (r.url().includes('/chat') && r.method() === 'POST') {
    const body = r.postData() ?? ''
    chatRequests.push({ url: r.url().replace(BASE, ''), len: body.length, at: Date.now() })
  }
})

async function enterNotebook() {
  await page.getByRole('button', { name: `打开笔记本 ${NB_TITLE}` }).click()
  await page.getByLabel('消息输入框').waitFor({ timeout: 15000 })
}

const textarea = () => page.getByLabel('消息输入框')
const sendBtn = () => page.getByRole('button', { name: '发送' })
const cancelBtn = () => page.getByRole('button', { name: '取消' })
const userBubbles = () => page.locator('.msg--user .msg__text')

async function cancelQuietly() {
  const btn = cancelBtn()
  if (await btn.count()) {
    await btn.click({ timeout: 3000 }).catch(() => {})
    await sleep(600)
  }
}

try {
  await uiLogin(page, USER, PASS)
  await shot(page, '02-01-home')
  await enterNotebook()
  await shot(page, '02-02-workspace-empty')

  // ---------------------------------------------------------- 1. 空输入
  {
    const before = await page.locator('.msg').count()
    const disabled = await sendBtn().isDisabled()
    for (let i = 0; i < 5; i += 1) await textarea().press('Enter')
    await sleep(1200)
    const after = await page.locator('.msg').count()
    const reqs = chatRequests.length
    await shot(page, '02-03-empty-enter5')
    put(
      disabled && after === before && reqs === 0 ? 'ok' : 'confirmed',
      'ui-empty-submit',
      {
        title: '空输入点发送 / 连按 5 次 Enter',
        expected: '发送按钮禁用、不产生请求、不新增消息',
        actual: `disabled=${disabled}, 消息 ${before}→${after}, 对话请求 ${reqs}`,
        severity: '一般',
      },
    )
  }

  // ---------------------------------------------------------- 2. 纯空格
  {
    await textarea().fill('   ')
    await sleep(300)
    const disabled = await sendBtn().isDisabled()
    const before = await page.locator('.msg').count()
    await textarea().press('Enter')
    await sleep(1000)
    const after = await page.locator('.msg').count()
    await shot(page, '02-04-spaces')
    put(disabled && after === before ? 'ok' : 'confirmed', 'ui-spaces-submit', {
      title: '只输入 3 个空格',
      expected: '按钮禁用 / Enter 不发送',
      actual: `disabled=${disabled}, 消息 ${before}→${after}`,
      severity: '一般',
    })
  }

  // ---------------------------------------------------------- 3. 纯换行
  {
    await textarea().fill('\n\n\n')
    await sleep(300)
    const disabled = await sendBtn().isDisabled()
    const before = await page.locator('.msg').count()
    await textarea().press('Enter')
    await sleep(900)
    const after = await page.locator('.msg').count()
    await shot(page, '02-05-newlines')
    put(disabled && after === before ? 'ok' : 'confirmed', 'ui-newlines-submit', {
      title: '只输入换行',
      expected: '按钮禁用 / Enter 不发送',
      actual: `disabled=${disabled}, 消息 ${before}→${after}`,
      severity: '一般',
    })
  }

  // ---------------------------------------------------------- 4. emoji / RTL / 零宽
  const weirdText = 'a\u200bb\u200dc\u2060d مرحبا بالعالم 🔥👨‍👩‍👧‍👦'
  {
    await textarea().fill(weirdText)
    await sendBtn().click()
    await sleep(3000)
    const bubbleText = (await userBubbles().last().textContent()) ?? ''
    await cancelQuietly()
    const same = bubbleText.trim() === weirdText.trim()
    await shot(page, '02-06-emoji-rtl-zwsp')
    put(same ? 'ok' : 'confirmed', 'ui-emoji-rtl-zwsp', {
      title: 'emoji / RTL / 零宽字符混排的消息',
      expected: '原样回显，不崩、不乱码成替换符',
      actual: `回显字符数 ${bubbleText.length}，期望 ${weirdText.length}，相等=${same}`,
      severity: '轻微',
      evidence: { consoleErrors: log.console.slice(-3) },
    })
  }

  // ---------------------------------------------------------- 5~8. XSS / Markdown / LaTeX 载荷
  const payloads = [
    ['ui-xss-img', '<img src=x onerror="window.__xss=1">'],
    ['ui-xss-script', '<script>window.__xss2=1</script>'],
    [
      'ui-md-breakage',
      '```\n未闭合代码块\n\n# 标题\n- ' + Array.from({ length: 100 }, (_, i) => `层${i}`).join('\n  - '),
    ],
    ['ui-md-table', `|${'列'.repeat(30)}|\n|${'---|'.repeat(30)}\n|${'值|'.repeat(300)}`],
    ['ui-md-jsimg', '![](javascript:alert(1)) [点我](javascript:alert(2))'],
    ['ui-latex-inject', '$\\href{javascript:alert(1)}{click}$ \\( 未闭合 $$ 嵌套 $$'],
    ['ui-latex-unclosed', '公式开始 \\( x^2 没有结束符，还有 $$ y $$ 和 \\[ z'],
  ]
  for (const [id, text] of payloads) {
    let dialogFired = false
    const onDialog = async (d) => {
      dialogFired = true
      await d.dismiss().catch(() => {})
    }
    page.on('dialog', onDialog)
    await textarea().fill(text)
    await sendBtn().click()
    await sleep(2500)
    const bubble = (await userBubbles().last().textContent()) ?? ''
    const xss = await page.evaluate(() => ({
      xss: window.__xss ?? null,
      xss2: window.__xss2 ?? null,
      imgs: document.querySelectorAll('.msg--user img').length,
      scripts: document.querySelectorAll('.msg--user script').length,
    }))
    await cancelQuietly()
    page.off('dialog', onDialog)
    const bad = dialogFired || xss.xss !== null || xss.xss2 !== null || xss.imgs > 0 || xss.scripts > 0
    await shot(page, `02-07-${id}`)
    put(bad ? 'confirmed' : 'ok', id, {
      title: `用户消息里的载荷：${text.slice(0, 50)}`,
      expected: '按纯文本回显，不执行、不解析成 DOM',
      actual: `弹窗=${dialogFired}, window.__xss=${xss.xss}, img=${xss.imgs}, script=${xss.scripts}, 回显长度=${bubble.length}`,
      severity: '阻断',
    })
  }

  // ---------------------------------------------------------- 9. 超长输入
  {
    const big = '这是很长的测试输入。'.repeat(10000) // 100k 字符
    const t0 = Date.now()
    await textarea().fill(big)
    const fillMs = Date.now() - t0
    const valueLen = await textarea().inputValue().then((v) => v.length)
    const reqsBefore = chatRequests.length
    const t1 = Date.now()
    await sendBtn().click()
    await sleep(8000)
    const sendMs = Date.now() - t1
    const newReqs = chatRequests.slice(reqsBefore)
    const stillStreaming = (await cancelBtn().count()) > 0
    // UI 是否还活着：能否继续输入
    await textarea().fill('还能输入吗')
    const responsive = (await textarea().inputValue()) === '还能输入吗'
    await shot(page, '02-08-100k')
    await cancelQuietly()
    put('ok', 'ui-100k-input', {
      title: '10 万字符消息（粘贴后发送）',
      expected: '能发出去或明确拒绝；不能卡死界面',
      actual: `fill ${fillMs}ms；inputValue 长度 ${valueLen}；点击后 ${sendMs}ms 内请求 ${newReqs.length} 个（body ${newReqs[0]?.len ?? '-'} 字节）；流式中=${stillStreaming}；界面仍可输入=${responsive}`,
      severity: 'info',
      evidence: { fillMs, sendMs, bodyLen: newReqs[0]?.len },
    })
    if (!responsive) {
      put('confirmed', 'ui-100k-freeze', {
        title: '超长消息导致界面卡死',
        expected: '不卡死',
        actual: '填完后无法继续输入',
        severity: '严重',
      })
    }
  }

  // ---------------------------------------------------------- 10. 超长无空格单词
  {
    const big = 'A'.repeat(50000)
    await textarea().fill(big)
    const valueLen = await textarea().inputValue().then((v) => v.length)
    const reqsBefore = chatRequests.length
    await sendBtn().click()
    await sleep(6000)
    const newReqs = chatRequests.slice(reqsBefore)
    await shot(page, '02-09-50k-word')
    await cancelQuietly()
    put('ok', 'ui-50k-word', {
      title: '5 万字符无空格单词',
      expected: '可发送或拒绝，界面不卡',
      actual: `输入长度 ${valueLen}；请求 ${newReqs.length} 个（body ${newReqs[0]?.len ?? '-'} 字节）`,
      severity: 'info',
    })
  }

  // ---------------------------------------------------------- 11. 双击发送
  {
    await page.evaluate(() => {
      document.querySelector('.message-list')?.setAttribute('data-probe', 'doubleclick')
    })
    await textarea().fill('双击发送测试：1+1=？')
    const before = chatRequests.length
    await sendBtn().dblclick()
    await sleep(4000)
    const after = chatRequests.length
    await shot(page, '02-10-doubleclick')
    await cancelQuietly()
    put(after - before === 1 ? 'ok' : 'confirmed', 'ui-double-click-send', {
      title: '双击「发送」',
      expected: '只发 1 次（按钮 isLoading 期间禁用）',
      actual: `实际发出 ${after - before} 个对话请求`,
      severity: '严重',
    })
  }

  // ---------------------------------------------------------- 12. 连按 Enter 5 次
  {
    await textarea().fill('连按 Enter 测试：2+2=？')
    const before = chatRequests.length
    for (let i = 0; i < 5; i += 1) {
      await textarea().press('Enter')
      await sleep(60)
    }
    await sleep(3000)
    const after = chatRequests.length
    await shot(page, '02-11-enter5')
    await cancelQuietly()
    put(after - before === 1 ? 'ok' : 'confirmed', 'ui-enter-5x', {
      title: '快速连按 5 次 Enter',
      expected: '只发 1 次',
      actual: `实际发出 ${after - before} 个对话请求`,
      severity: '严重',
    })
  }

  // ---------------------------------------------------------- 13. 回答未完成时再发
  {
    await textarea().fill('这条会慢慢回答，请详细讲一下 TCP 三次握手。')
    await sendBtn().click()
    await sleep(2500)
    const loading = (await cancelBtn().count()) > 0
    await textarea().fill('还没答完就再发一条')
    const sendVisible = await sendBtn().count()
    const sendDisabled = sendVisible ? await sendBtn().isDisabled() : null
    const before = chatRequests.length
    await textarea().press('Enter')
    await sleep(2500)
    const after = chatRequests.length
    await shot(page, '02-12-second-while-loading')
    await cancelQuietly()
    put(after - before === 0 && loading ? 'ok' : 'confirmed', 'ui-second-while-loading', {
      title: '回答生成中再发第二条',
      expected: '输入框仍在但发不出去（按钮变取消），不会并发两条',
      actual: `流式中=${loading}；发送按钮存在=${sendVisible ? 1 : 0}（disabled=${sendDisabled}）；新增请求 ${after - before}`,
      severity: '严重',
    })
  }

  // ---------------------------------------------------------- 14. 取消后状态
  {
    await textarea().fill('取消后是否留下半截回答？')
    await sendBtn().click()
    await sleep(2500)
    await cancelQuietly()
    const cancelledText = await page.locator('.chat-box__cancelled').textContent().catch(() => null)
    const emptyAssistant = await page
      .locator('.msg--assistant')
      .last()
      .evaluate((el) => (el.textContent ?? '').trim().length)
      .catch(() => -1)
    await shot(page, '02-13-after-cancel')
    put('ok', 'ui-cancel-state', {
      title: '点「取消」后的界面状态',
      expected: '显示「已取消本次提问」，不残留空的助手气泡',
      actual: `取消提示=${JSON.stringify(cancelledText)}；最后一条助手气泡文本长度=${emptyAssistant}`,
      severity: '轻微',
    })
    if (emptyAssistant === 0) {
      put('confirmed', 'ui-cancel-empty-bubble', {
        title: '取消后残留空助手气泡',
        expected: '移除空气泡',
        actual: '留下一个内容为空的 assistant 气泡',
        severity: '轻微',
      })
    }
  }

  await shot(page, '02-14-final')
} catch (e) {
  console.log('脚本异常：', String(e).slice(0, 500))
  await shot(page, '02-99-error').catch(() => {})
  put('unconfirmed', 'ui-input-batch', {
    title: '输入层批次中断',
    actual: String(e).slice(0, 400),
    severity: '未验证',
  })
} finally {
  const consoleErrors = log.console.filter((c) => c.startsWith('error'))
  saveJson('02-console.json', { console: log.console, pageerror: log.pageerror, net: log.net })
  console.log(`\n=== 2 号完成：${results.length} 项，确认 ${results.filter((r) => r.kind === 'confirmed').length} 项 ===`)
  for (const c of results.filter((r) => r.kind === 'confirmed')) {
    console.log(`- [${c.severity}] ${c.title}\n    ${c.actual}`)
  }
  console.log('页面错误：', JSON.stringify(log.pageerror.slice(0, 5)))
  console.log('控制台错误：', JSON.stringify(consoleErrors.slice(0, 5)))
  saveJson('02-results.json', results)
  await browser.close()
}
