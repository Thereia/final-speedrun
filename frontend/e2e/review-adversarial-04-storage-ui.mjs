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
 * 4 号：登录态存储、断网、视口/缩放、UI 上传。
 */
const state = JSON.parse(fs.readFileSync(path.join(DATA_DIR, 'setup.json'), 'utf8'))
const USER = state.userA.username
const USER_B = state.userB.username
const PASS = state.password
const NB_TITLE = 'QA-A-主笔记本'
const FIX = path.join(DATA_DIR, 'fixtures')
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

async function openWorkspace(p = page) {
  await goHome(p)
  const card = p.getByRole('button', { name: `打开笔记本 ${NB_TITLE}` })
  await card.waitFor({ timeout: 20000 })
  await card.click()
  await p.getByLabel('消息输入框').waitFor({ timeout: 20000 })
}

try {
  await uiLogin(page, USER, PASS)

  // -------------------------------------------------- 1. token 改成乱码
  {
    await page.evaluate(() => localStorage.setItem('access_token', 'garbage-token'))
    const t0 = Date.now()
    await page.reload({ waitUntil: 'domcontentloaded' })
    await sleep(500)
    await shot(page, '04-01-garbage-token-500ms')
    const mid = (await page.locator('body').innerText()).slice(0, 200)
    await sleep(4000)
    await shot(page, '04-02-garbage-token-4s')
    const final = (await page.locator('body').innerText()).slice(0, 200)
    const loginVisible = (await page.getByLabel('用户名').count()) > 0
    const tokenAfter = await page.evaluate(() => localStorage.getItem('access_token'))
    put(loginVisible ? 'ok' : 'confirmed', 'ls-garbage-token', {
      title: '把 localStorage 里的 access_token 改成乱码后刷新',
      expected: '401 → 清理本地登录态 → 回到登录页',
      actual: `回到登录页=${loginVisible}；token 值已清除=${tokenAfter === null}；500ms 时正文=${JSON.stringify(mid.slice(0, 60))}；4s 时=${JSON.stringify(final.slice(0, 60))}；耗时 ${Date.now() - t0}ms`,
      severity: '严重',
    })
  }

  // -------------------------------------------------- 2. token 置空 / 清空全部
  {
    await uiLogin(page, USER, PASS)
    await page.evaluate(() => {
      localStorage.setItem('access_token', '')
      localStorage.removeItem('refresh_token')
    })
    await page.reload({ waitUntil: 'domcontentloaded' })
    await sleep(2500)
    const loginVisible = (await page.getByLabel('用户名').count()) > 0
    await shot(page, '04-03-empty-token')
    put(loginVisible ? 'ok' : 'confirmed', 'ls-empty-token', {
      title: 'access_token 置空字符串后刷新',
      expected: '视为未登录，落到登录页',
      actual: `登录页可见=${loginVisible}`,
      severity: '一般',
    })

    await uiLogin(page, USER, PASS)
    await page.evaluate(() => localStorage.clear())
    await page.reload({ waitUntil: 'domcontentloaded' })
    await sleep(2500)
    const loginVisible2 = (await page.getByLabel('用户名').count()) > 0
    await shot(page, '04-04-cleared-localstorage')
    put(loginVisible2 ? 'ok' : 'confirmed', 'ls-cleared', {
      title: '清空整个 localStorage 后刷新',
      expected: '回到登录页，不报错',
      actual: `登录页可见=${loginVisible2}`,
      severity: '一般',
    })
  }

  // -------------------------------------------------- 3. 用户名与 token 不属于同一个账号
  {
    await uiLogin(page, USER, PASS)
    await page.evaluate(
      ([tok, name]) => {
        localStorage.setItem('access_token', tok)
        localStorage.setItem('username', name)
      },
      [state.userB.access_token, USER_B],
    )
    await page.reload({ waitUntil: 'domcontentloaded' })
    await sleep(2500)
    await shot(page, '04-05-token-of-other-user')
    const notebooksOfB = await page
      .locator('.notebook-card__title')
      .allTextContents()
      .catch(() => [])
    const seesTitleA = notebooksOfB.includes(NB_TITLE)
    put(!seesTitleA ? 'ok' : 'confirmed', 'ls-swap-token', {
      title: '把 localStorage 换成 B 的 token（用户名也是 B）',
      expected: '按 token 身份工作，只能看到 B 的笔记本',
      actual: `看到 A 的笔记本=${seesTitleA}；列表=${JSON.stringify(notebooksOfB.slice(0, 6))}`,
      severity: '阻断',
    })
    // 换回 A，供后续步骤使用
    await uiLogin(page, USER, PASS)
  }

  // -------------------------------------------------- 4. 断网后发消息
  {
    await openWorkspace()
    await ctx.setOffline(true)
    await page.getByLabel('消息输入框').fill('断网状态下提问：这会被发出去吗？')
    await page.getByRole('button', { name: '发送', exact: true }).click()
    await sleep(4000)
    const errorText = await page.locator('.chat-box__error').textContent().catch(() => null)
    const interruptedText = await page.locator('.chat-box__interrupted').textContent().catch(() => null)
    const draft = await page.getByLabel('消息输入框').inputValue()
    const stillLoading = await page.getByRole('button', { name: '取消', exact: true }).count()
    await shot(page, '04-06-offline-send')
    const explicit = !!(errorText || interruptedText)
    put(explicit && stillLoading === 0 ? 'ok' : 'confirmed', 'offline-send', {
      title: '断网后点发送',
      expected: '明确提示网络异常，恢复草稿，不卡在「正在思考」',
      actual: `error 提示=${JSON.stringify(errorText)}；interrupted 提示=${JSON.stringify(interruptedText)}；草稿恢复=${JSON.stringify(draft.slice(0, 30))}；仍在 loading=${stillLoading}`,
      severity: '一般',
    })
    if (interruptedText && interruptedText.includes('已保留已生成的内容')) {
      put('confirmed', 'offline-misleading-banner', {
        title: '断网时提示「已保留已生成的内容」，但一个字都没生成',
        expected: '应提示「网络异常，发送失败」，不要声称保留了生成内容',
        actual: `实际提示=${JSON.stringify(interruptedText.trim())}；该轮助手气泡文本长度=${
          await page.locator('.msg--assistant').last().textContent().then((t) => (t ?? '').trim().length).catch(() => 0)
        }`,
        severity: '一般',
      })
    }

    // 恢复网络后重发
    await ctx.setOffline(false)
    const t0 = Date.now()
    await page.getByRole('button', { name: '发送', exact: true }).click()
    await sleep(3000)
    const recovered = (await page.getByRole('button', { name: '取消', exact: true }).count()) > 0
    await shot(page, '04-07-online-retry')
    await page.getByRole('button', { name: '取消', exact: true }).click().catch(() => {})
    put(recovered ? 'ok' : 'confirmed', 'offline-then-online', {
      title: '断网失败后恢复网络重发',
      expected: '能正常重新发起',
      actual: `恢复后进入流式=${recovered}（${Date.now() - t0}ms 内）`,
      severity: '一般',
    })
  }

  // -------------------------------------------------- 5. 窄屏 320px
  {
    await openWorkspace()
    await page.setViewportSize({ width: 320, height: 640 })
    await sleep(1200)
    const overflow = await page.evaluate(() => ({
      scrollWidth: document.documentElement.scrollWidth,
      clientWidth: document.documentElement.clientWidth,
      bodyScroll: document.body.scrollWidth,
    }))
    await shot(page, '04-08-width-320-workspace', { fullPage: false })
    await goHome()
    await sleep(800)
    const overflowHome = await page.evaluate(() => ({
      scrollWidth: document.documentElement.scrollWidth,
      clientWidth: document.documentElement.clientWidth,
    }))
    await shot(page, '04-09-width-320-home')
    const bad = overflow.scrollWidth > overflow.clientWidth + 2 || overflowHome.scrollWidth > overflowHome.clientWidth + 2
    put(bad ? 'confirmed' : 'ok', 'viewport-320', {
      title: '窗口宽度 320px',
      expected: '不出现横向滚动条 / 内容不被裁切',
      actual: `工作区 scrollWidth=${overflow.scrollWidth} clientWidth=${overflow.clientWidth}；首页 scrollWidth=${overflowHome.scrollWidth} clientWidth=${overflowHome.clientWidth}`,
      severity: '一般',
    })
    await page.setViewportSize({ width: 1440, height: 900 })
  }

  // -------------------------------------------------- 6. 缩放 200% / 50%（用 CSS zoom 近似，报告里注明方法）
  {
    await openWorkspace()
    for (const [id, zoom, name] of [
      ['zoom-200', '2', '04-10-zoom-200'],
      ['zoom-50', '0.5', '04-11-zoom-50'],
    ]) {
      await page.evaluate((z) => {
        document.documentElement.style.zoom = z
      }, zoom)
      await sleep(800)
      const m = await page.evaluate(() => ({
        scrollWidth: document.documentElement.scrollWidth,
        clientWidth: document.documentElement.clientWidth,
        scrollHeight: document.documentElement.scrollHeight,
        clientHeight: document.documentElement.clientHeight,
      }))
      await shot(page, name)
      const bad = m.scrollWidth > m.clientWidth + 2
      put(bad ? 'confirmed' : 'ok', id, {
        title: `页面缩放到 ${zoom === '2' ? '200%' : '50%'}（CSS zoom 近似）`,
        expected: '不出现横向溢出',
        actual: `scrollWidth=${m.scrollWidth} clientWidth=${m.clientWidth} scrollHeight=${m.scrollHeight} clientHeight=${m.clientHeight}`,
        severity: '轻微',
      })
    }
    await page.evaluate(() => {
      document.documentElement.style.zoom = ''
    })
  }

  // -------------------------------------------------- 7. UI 上传各种文件
  const uploadFile = async (name, buffer, mime, filePath) => {
    const input = page.locator('.file-panel__input')
    if (filePath) {
      await input.setInputFiles(filePath)
    } else {
      await input.setInputFiles({ name, mimeType: mime || 'application/octet-stream', buffer })
    }
    // 等 feedback 或 进度条结束
    for (let i = 0; i < 60; i += 1) {
      await sleep(500)
      const busy = await page.locator('.file-panel__progress').count()
      const fb = await page.locator('.file-panel__feedback').textContent().catch(() => null)
      if (!busy && fb) return fb.trim()
    }
    return (await page.locator('.file-panel__feedback').textContent().catch(() => null))?.trim() ?? null
  }

  {
    await openWorkspace()
    // 7.1 .txt（前端后缀拦截）
    const fbTxt = await uploadFile('notes.txt', Buffer.from('hello'), 'text/plain')
    await shot(page, '04-12-upload-txt')
    put(fbTxt?.includes('只支持') ? 'ok' : 'confirmed', 'ui-upload-txt', {
      title: '上传 .txt',
      expected: '前端直接拒绝并提示只支持 PDF/DOCX',
      actual: `提示=${JSON.stringify(fbTxt)}`,
      severity: '轻微',
    })

    // 7.2 0 字节 pdf
    const fbEmpty = await uploadFile('empty.pdf', fs.readFileSync(path.join(FIX, 'empty.pdf')), 'application/pdf')
    await shot(page, '04-13-upload-empty-pdf')
    put(fbEmpty?.includes('文件内容为空') ? 'ok' : 'confirmed', 'ui-upload-empty-pdf', {
      title: '上传 0 字节 .pdf',
      expected: '提示「文件内容为空」',
      actual: `提示=${JSON.stringify(fbEmpty)}`,
      severity: '轻微',
    })

    // 7.3 损坏 docx
    const fbCorrupt = await uploadFile('corrupt.docx', fs.readFileSync(path.join(FIX, 'corrupt.docx')))
    await shot(page, '04-14-upload-corrupt-docx')
    put('ok', 'ui-upload-corrupt-docx', {
      title: '上传随机字节改名的 .docx（观察用户看到什么）',
      expected: '可理解的解析失败提示',
      actual: `提示=${JSON.stringify(fbCorrupt)}`,
      severity: fbCorrupt && fbCorrupt.includes('500') ? '严重' : '一般',
      evidence: { rawFeedback: fbCorrupt },
    })
    if (fbCorrupt && /500|请求失败/.test(fbCorrupt)) {
      put('confirmed', 'ui-upload-corrupt-msg', {
        title: '损坏 docx 上传失败时只显示「请求失败（HTTP 500）」',
        expected: '应提示文件损坏/无法解析，并说明换文件',
        actual: `提示=${JSON.stringify(fbCorrupt)}`,
        severity: '一般',
      })
    }

    // 7.4 正常 docx
    const fbValid = await uploadFile('ui-valid.docx', fs.readFileSync(path.join(FIX, 'valid.docx')))
    await shot(page, '04-15-upload-valid')
    const fileCount = await page.locator('.file-panel__item').count()
    put(fbValid && /已上传|已加入/.test(fbValid) ? 'ok' : 'confirmed', 'ui-upload-valid', {
      title: '上传正常 docx',
      expected: '提示上传成功，列表出现该文件',
      actual: `提示=${JSON.stringify(fbValid)}；文件条目=${fileCount}`,
      severity: '一般',
    })

    // 7.5 同一文件连续上传 3 次
    const fps = []
    for (let i = 0; i < 3; i += 1) {
      fps.push(await uploadFile('ui-valid.docx', fs.readFileSync(path.join(FIX, 'valid.docx'))))
    }
    const countAfter = await page.locator('.file-panel__item').count()
    await shot(page, '04-16-upload-same-3x')
    put(countAfter === fileCount ? 'ok' : 'confirmed', 'ui-upload-same-3x', {
      title: '同一文件连续上传 3 次',
      expected: '去重提示（内容已存在，直接复用），列表条目不增加',
      actual: `提示=${JSON.stringify(fps)}；条目 ${fileCount}→${countAfter}`,
      severity: '轻微',
    })

    // 7.6 50MB
    const t0 = Date.now()
    const fbBig = await uploadFile('huge-50mb.pdf', null, 'application/pdf', path.join(FIX, 'huge-50mb.pdf'))
    const bigMs = Date.now() - t0
    await shot(page, '04-17-upload-50mb')
    put('ok', 'ui-upload-50mb', {
      title: '上传 50MB .pdf（界面表现）',
      expected: '要么拒绝并说明大小上限，要么成功；不应无反馈',
      actual: `${bigMs}ms 后提示=${JSON.stringify(fbBig)}`,
      severity: 'info',
    })
    if (fbBig && /500/.test(fbBig)) {
      put('confirmed', 'ui-upload-50mb-500', {
        title: '50MB 文件上传返回 500，界面只显示「请求失败（HTTP 500）」',
        expected: '应明确「文件过大」上限（如 413/413 提示）',
        actual: `提示=${JSON.stringify(fbBig)}，耗时 ${bigMs}ms`,
        severity: '一般',
      })
    }
  }

  // -------------------------------------------------- 8. 上传后立刻删除再提问
  {
    const filesBefore = await page.locator('.file-panel__item').count()
    // 删掉最后一条
    const items = page.locator('.file-panel__item')
    const last = items.last()
    const delBtn = last.getByRole('button')
    await delBtn.click()
    await sleep(2000)
    const filesAfter = await page.locator('.file-panel__item').count()
    await shot(page, '04-18-after-file-delete')
    put(filesAfter === filesBefore - 1 ? 'ok' : 'confirmed', 'ui-delete-file', {
      title: '在文件面板点删除',
      expected: '二次确认后条目消失',
      actual: `条目 ${filesBefore}→${filesAfter}`,
      severity: '轻微',
    })

    // 没有文件时提问
    await page.getByLabel('消息输入框').fill('笔记本里已经没有文件了，还能回答吗？')
    await page.getByRole('button', { name: '发送', exact: true }).click()
    await sleep(6000)
    const err = await page.locator('.chat-box__error').textContent().catch(() => null)
    const stageAttr = await page.locator('.chat-box').getAttribute('data-stage')
    await shot(page, '04-19-chat-after-file-delete')
    put(!err ? 'ok' : 'confirmed', 'ui-chat-after-file-delete', {
      title: '删光文件后继续提问',
      expected: '正常作答（仅不引用文件）或明确提示没有资料',
      actual: `错误=${JSON.stringify(err)}；stage=${stageAttr}`,
      severity: '一般',
    })
    await page.getByRole('button', { name: '取消', exact: true }).click().catch(() => {})
  }
} catch (e) {
  console.log('脚本异常：', String(e).slice(0, 600))
  await shot(page, '04-99-error').catch(() => {})
  put('unconfirmed', 'storage-upload-batch', { title: '批次中断', actual: String(e).slice(0, 400), severity: '未验证' })
} finally {
  saveJson('04-console.json', { console: log.console, pageerror: log.pageerror, net: log.net })
  saveJson('04-results.json', results)
  console.log(`\n=== 4 号完成：${results.length} 项，确认 ${results.filter((r) => r.kind === 'confirmed').length} 项 ===`)
  for (const c of results.filter((r) => r.kind === 'confirmed')) {
    console.log(`- [${c.severity}] ${c.title}\n    ${c.actual}`)
  }
  console.log('页面错误：', JSON.stringify(log.pageerror.slice(0, 6)))
  console.log('控制台错误：', JSON.stringify(log.console.filter((c) => c.startsWith('error')).slice(0, 6)))
  await browser.close()
}
