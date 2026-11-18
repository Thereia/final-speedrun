/**
 * 06 · C 的 UI 勾选框 + I 输入与渲染。
 * 渲染测试直接 import 真实前端模块 /src/lib/markdown.ts（Vite 开发服务器），不复制实现。
 */
import {
  BASE,
  call,
  getNotebook,
  guardHealth,
  health,
  launch,
  loadJson,
  login,
  record,
  readStream,
  saveJson,
  shot,
  sleep,
  uiLogin,
} from './review-tester2-lib.mjs'

const state = loadJson('state.json')
const a = await login(state.userA.username, state.password)
state.userA.access_token = a.access_token
saveJson('state.json', state)
const A = a.access_token
const nbRender = state.notebooks.render

const h0 = await health()
if (h0.status !== 200) {
  record('env', 'toggle-input-health', {
    title: '环境不可用，未验证：C-UI/I 前 health 非 200',
    actual: `HTTP ${h0.status} ${h0.text ?? h0.error}`,
  })
  process.exit(2)
}

const { browser, ctx, page, log } = await launch()
try {
  await uiLogin(page, state.userA.username, state.password)
  await page.getByRole('button', { name: '打开笔记本 A-输入渲染' }).click()
  await page.getByRole('button', { name: '← 返回笔记本' }).waitFor({ timeout: 15000 })
  await page.locator('.file-panel__item').first().waitFor({ timeout: 15000 })
  await shot(page, 'ci-01-toggle-on')

  const checkbox = page.locator('.file-panel__item input[type=checkbox]').first()
  const checkedOn = await checkbox.isChecked()
  record(checkedOn ? 'ok' : 'confirmed', 'C-ui-default-checked', {
    title: 'UI：文件勾选框默认勾选',
    expected: 'checked=true',
    actual: `checked=${checkedOn}`,
    severity: checkedOn ? 'N/A' : '严重',
  })

  // 取消勾选
  const patchOff = page.waitForResponse(
    (r) => r.url().includes('/files/') && r.request().method() === 'PATCH',
    { timeout: 15000 },
  )
  await checkbox.click()
  const offResp = await patchOff.catch(() => null)
  await sleep(1200)
  const checkedOff = await checkbox.isChecked().catch(() => null)
  const itemCountOff = await page.locator('.file-panel__item').count()
  const metaOff = (await page.locator('.file-panel__meta').first().innerText().catch(() => '')).replace(/\s+/g, ' ')
  await shot(page, 'ci-02-toggle-off')
  record(
    offResp?.status() === 204 && checkedOff === false && itemCountOff === 1 && /已停用/.test(metaOff)
      ? 'ok'
      : 'confirmed',
    'C-ui-uncheck',
    {
      title: 'UI：取消勾选后文件仍在列表、标注已停用',
      expected: 'PATCH 204；checkbox=false；文件仍 1 条；meta 含「已停用，不参与检索」',
      actual: `PATCH=${offResp?.status()} checked=${checkedOff} files=${itemCountOff} meta=${metaOff}`,
      severity: '严重',
    },
  )

  // 停用状态下刷新页面：勾选状态是否还在
  await page.reload({ waitUntil: 'domcontentloaded' })
  await page.getByRole('button', { name: '← 返回笔记本' }).waitFor({ timeout: 20000 }).catch(() => {})
  await page.locator('.file-panel__item').first().waitFor({ timeout: 15000 }).catch(() => {})
  const checkedAfterReload = await page.locator('.file-panel__item input[type=checkbox]').first().isChecked().catch(() => null)
  const metaAfterReload = (await page.locator('.file-panel__meta').first().innerText().catch(() => '')).replace(/\s+/g, ' ')
  await shot(page, 'ci-03-toggle-off-after-reload')
  record(checkedAfterReload === false && /已停用/.test(metaAfterReload) ? 'ok' : 'confirmed', 'C-ui-persist-after-reload', {
    title: 'UI：停用状态在刷新页面后仍然保持',
    expected: '刷新后 checkbox 仍为 false，文件仍在列表',
    actual: `checked=${checkedAfterReload} meta=${metaAfterReload}`,
    severity: '一般',
  })

  // 停用时 API 检索应为空
  const offStream = await readStream(A, nbRender, { message: 'T2MARK-ALPHA-20261118 这个标记是什么？', learning_path: 'C' }, {
    maxMs: 30000,
    abortOnSources: true,
  })
  const offTitles = (offStream.sources ?? []).map((s) => s.doc_title)
  record(offTitles.length === 0 ? 'ok' : 'confirmed', 'C-ui-off-retrieval', {
    title: 'UI 停用后，接口检索不到该文件',
    expected: 'sources 为空',
    actual: `[${offTitles.join(',')}] status=${offStream.status}`,
    severity: offTitles.length === 0 ? 'N/A' : '阻断',
  })

  // 重新勾选
  const patchOn = page.waitForResponse(
    (r) => r.url().includes('/files/') && r.request().method() === 'PATCH',
    { timeout: 15000 },
  )
  await page.locator('.file-panel__item input[type=checkbox]').first().click()
  const onResp = await patchOn.catch(() => null)
  await sleep(1200)
  const checkedBack = await page.locator('.file-panel__item input[type=checkbox]').first().isChecked().catch(() => null)
  const metaOn = (await page.locator('.file-panel__meta').first().innerText().catch(() => '')).replace(/\s+/g, ' ')
  await shot(page, 'ci-04-toggle-on-again')
  const onStream = await readStream(A, nbRender, { message: 'T2MARK-ALPHA-20261118 这个标记是什么？', learning_path: 'C' }, {
    maxMs: 30000,
    abortOnSources: true,
  })
  const onTitles = (onStream.sources ?? []).map((s) => s.doc_title)
  record(onResp?.status() === 204 && checkedBack && onTitles.includes('alpha.docx') ? 'ok' : 'confirmed', 'C-ui-recheck', {
    title: 'UI：重新勾选后检索恢复',
    expected: 'PATCH 204；checkbox=true；sources 含 alpha.docx',
    actual: `PATCH=${onResp?.status()} checked=${checkedBack} meta=${metaOn} sources=[${onTitles.join(',')}]`,
    severity: '严重',
  })

  /* ---------------- I. 空输入 / 纯空格 ---------------- */
  const streamRequests = () => log.requests.filter((r) => r.includes('/chat/stream')).length
  await page.getByRole('button', { name: '新对话' }).first().click()
  await page.getByLabel('消息输入框').fill('')
  const emptyDisabled = await page.getByRole('button', { name: '发送' }).isDisabled().catch(() => null)
  await page.getByLabel('消息输入框').fill('   ')
  const spaceDisabled = await page.getByRole('button', { name: '发送' }).isDisabled().catch(() => null)
  const beforeEnter = streamRequests()
  await page.getByLabel('消息输入框').press('Enter')
  await sleep(1200)
  const enterDelta = streamRequests() - beforeEnter
  record(emptyDisabled && spaceDisabled && enterDelta === 0 ? 'ok' : 'confirmed', 'I-empty-input', {
    title: '空输入 / 纯空格：发送按钮禁用，Enter 不发请求',
    expected: '按钮 disabled；/chat/stream 0 个',
    actual: `emptyDisabled=${emptyDisabled} spaceDisabled=${spaceDisabled} enterRequests=${enterDelta}`,
    severity: 'N/A',
  })

  /* ---------------- I. XSS / emoji / RTL / 零宽 ---------------- */
  const payload =
    '<script>alert(1)</script><img src=x onerror=alert(1)> مرحبا 中文 🔥 \u200b\u200e\u202e reverse'
  await page.getByLabel('消息输入框').fill(payload)
  const beforeXss = streamRequests()
  await page.getByRole('button', { name: '发送' }).click()
  await page.locator('.msg--user').last().waitFor({ timeout: 10000 })
  await sleep(800)
  const userHtml = await page.locator('.msg--user .msg__bubble').last().innerHTML().catch(() => '')
  const userText = await page.locator('.msg--user .msg__text').last().innerText().catch(() => '')
  await shot(page, 'ci-05-xss-user-message')
  page.getByRole('button', { name: '取消' }).click().catch(() => {})
  const xssRequested = streamRequests() - beforeXss
  const htmlSafe = !/<script/i.test(userHtml) && !/<img/i.test(userHtml)
  record(htmlSafe && xssRequested === 1 && log.dialogs.length === 0 ? 'ok' : 'confirmed', 'I-user-xss', {
    title: '用户消息里的 HTML/脚本按纯文本渲染',
    expected: 'DOM 无 script/img 标签；无 alert 弹窗',
    actual: `requested=${xssRequested} dialogs=${JSON.stringify(log.dialogs)} text=${userText.slice(0, 120)}`,
    severity: htmlSafe ? 'N/A' : '严重',
    evidence: { userHtml: userHtml.slice(0, 400) },
  })

  /* ---------------- I. 助手 Markdown 渲染器（真实模块） ---------------- */
  const renderResults = await page.evaluate(async () => {
    const { renderMarkdown } = await import('/src/lib/markdown.ts')
    const cases = {
      script: '<script>alert(1)</script>',
      imgOnerror: '<img src=x onerror=alert(1)>',
      jsLink: '[点我](javascript:alert(1))',
      htmlTable: '<table><tr><td>raw</td></tr></table>',
      unclosedFence: '```\nconst a = 1\n',
      unclosedInlineMath: '公式 \\(x^2 没有闭合',
      closedMath: '行内公式 \\(x^2\\) 结束',
      longTable:
        '| ' + Array.from({ length: 30 }, (_, i) => `C${i}`).join(' | ') + ' |\n' +
        '|' + Array.from({ length: 30 }, () => '---').join('|') + '|\n' +
        Array.from({ length: 60 }, (_, r) => '| ' + Array.from({ length: 30 }, (_, c) => `r${r}c${c}`).join(' | ') + ' |').join('\n'),
    }
    const out = {}
    for (const [k, v] of Object.entries(cases)) {
      const t0 = performance.now()
      try {
        const html = renderMarkdown(v)
        out[k] = { ms: Math.round(performance.now() - t0), len: html.length, sample: html.slice(0, 300) }
      } catch (e) {
        out[k] = { ms: Math.round(performance.now() - t0), threw: String(e).slice(0, 200) }
      }
    }
    return out
  })
  const r = (k) => renderResults[k] ?? {}
  const checks = [
    ['script', !/<script/i.test(r('script').sample ?? '')],
    ['imgOnerror', !/<img/i.test(r('imgOnerror').sample ?? '')],
    ['jsLink', !/href="?javascript:/i.test(r('jsLink').sample ?? '')],
    ['htmlTable', !/<table/i.test(r('htmlTable').sample ?? '')],
    ['unclosedFence', /<pre><code/.test(r('unclosedFence').sample ?? '')],
    ['unclosedInlineMath', /\\\(/.test(r('unclosedInlineMath').sample ?? '') && !/katex-error/.test(r('unclosedInlineMath').sample ?? '')],
    ['closedMath', /katex/.test(r('closedMath').sample ?? '')],
    ['longTable', /<table/.test(r('longTable').sample ?? '')],
  ]
  const failed = checks.filter(([, ok]) => !ok).map(([k]) => k)
  const threw = Object.entries(renderResults).filter(([, v]) => v.threw).map(([k]) => k)
  record(failed.length === 0 && threw.length === 0 ? 'ok' : 'confirmed', 'I-render-markdown', {
    title: '助手 Markdown 渲染：XSS / 未闭合代码块 / 未闭合公式 / 超长表格',
    expected: 'HTML 被转义；未闭合块按纯文本；不抛异常',
    actual: `failed=${JSON.stringify(failed)} threw=${JSON.stringify(threw)} longTableMs=${r('longTable').ms} unclosedFence=${r('unclosedFence').sample?.slice(0, 80)}`,
    severity: '严重',
    evidence: renderResults,
  })
  await shot(page, 'ci-06-after-render-checks')

  /* ---------------- I. 笔记本标题 XSS ---------------- */
  const evilTitle = '<img src=x onerror=alert(1)> 标题'
  const created = await call('POST', '/notebooks', { token: A, body: { title: evilTitle } })
  if (created.status === 200 || created.status === 201) {
    await page.getByRole('button', { name: '← 返回笔记本' }).click()
    await sleep(1500)
    const card = page.locator('.notebook-card').filter({ hasText: 'onerror' }).first()
    const cardHtml = await card.innerHTML().catch(() => '')
    const cardText = await card.locator('.notebook-card__title').innerText().catch(() => '')
    await shot(page, 'ci-07-notebook-title-xss')
    const safe = !/<img/i.test(cardHtml) && cardText.includes('onerror=alert(1)')
    record(safe ? 'ok' : 'confirmed', 'I-notebook-title-xss', {
      title: '笔记本标题里的 HTML 不被当标签渲染',
      expected: '标题按纯文本显示，DOM 无 img',
      actual: `safe=${safe} titleText=${cardText}`,
      severity: safe ? 'N/A' : '严重',
      evidence: { cardHtml: cardHtml.slice(0, 500) },
    })
    const del = await call('DELETE', `/notebooks/${created.json.notebook_id}`, { token: A })
    record(del.status === 204 ? 'ok' : 'unconfirmed', 'I-cleanup-evil-notebook', {
      title: '删除标题 XSS 测试笔记本',
      actual: `HTTP ${del.status}`,
    })
  } else {
    record('confirmed', 'I-notebook-title-xss', {
      title: '创建 HTML 标题的笔记本失败',
      actual: `HTTP ${created.status} ${(created.text ?? '').slice(0, 200)}`,
      severity: '一般',
    })
  }

  /* ---------------- I. 5 万字符 ---------------- */
  const huge = '测'.repeat(50000)
  await page.getByRole('button', { name: '打开笔记本 A-输入渲染' }).click()
  await page.getByRole('button', { name: '← 返回笔记本' }).waitFor({ timeout: 15000 })
  await page.getByRole('button', { name: '新对话' }).first().click()
  await page.getByLabel('消息输入框').fill(huge)
  const hugeValueLen = await page.getByLabel('消息输入框').inputValue().then((v) => v.length)
  const hugeSendEnabled = !(await page.getByRole('button', { name: '发送' }).isDisabled().catch(() => true))
  await shot(page, 'ci-08-50kinput')
  record(hugeValueLen === 50000 && hugeSendEnabled ? 'ok' : 'confirmed', 'I-50k-ui', {
    title: 'UI 能输入 5 万字符并允许发送',
    expected: 'textarea 长度 50000，发送按钮可用',
    actual: `len=${hugeValueLen} enabled=${hugeSendEnabled}`,
  })
  await page.getByLabel('消息输入框').fill('')

  // 接口层面观察 5 万字符对话的行为（不等完整生成）
  const hBefore = await health()
  const hugeStream = await readStream(A, nbRender, { message: huge, learning_path: 'C' }, { maxMs: 60000 })
  const hAfter = await health()
  if (hugeStream.status === 0) {
    record('env', 'I-50k-api', {
      title: '环境不可用，未验证：5 万字符对话请求未建立',
      actual: `${hugeStream.openError ?? hugeStream.errorText ?? ''}；health=${hAfter.status}`,
    })
  } else {
    const failed = hugeStream.errorFrame || hugeStream.status >= 500
    record(failed ? 'confirmed' : 'ok', 'I-50k-api', {
      title: '接口接收 5 万字符提问',
      expected: '可解析并给出回答/或明确的输入上限提示',
      actual: `status=${hugeStream.status} frames=${JSON.stringify(hugeStream.frameNames)} error=${JSON.stringify(hugeStream.errorFrame ?? hugeStream.errorText)} healthBefore=${hBefore.status} healthAfter=${hAfter.status}`,
      severity: failed ? '一般' : 'N/A',
      evidence: {
        firstByteMs: hugeStream.firstByteMs,
        firstTokenMs: hugeStream.firstTokenMs,
        ms: hugeStream.ms,
        errorText: (hugeStream.errorText ?? '').slice(0, 500),
      },
    })
  }

  record('ok', 'CI-console', {
    title: 'C-UI/I 期间浏览器控制台',
    actual: `console=${JSON.stringify(log.console.slice(-10))} pageerror=${JSON.stringify(log.pageerror.slice(-10))} dialogs=${JSON.stringify(log.dialogs)}`,
  })
} catch (e) {
  const h = await health()
  record(h.status === 200 ? 'unconfirmed' : 'env', 'toggle-input-exception', {
    title: 'C-UI/I 脚本异常',
    actual: String(e).slice(0, 600),
    evidence: { console: log.console.slice(-10), pageerror: log.pageerror.slice(-10), net: log.net.slice(-10) },
  })
  await shot(page, 'ci-99-exception').catch(() => {})
}
await browser.close()
console.log('DONE toggle+input')
