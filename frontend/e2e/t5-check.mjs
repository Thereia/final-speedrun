import { chromium } from 'playwright'

/**
 * t5 浏览器验收：对着 e2e/t5-stream-server.mjs 的假 SSE 服务跑构建产物。
 * 覆盖：逐字渲染、阶段文案、来源折叠区、done 写 session、取消、断流、error 帧。
 */
const BASE = process.env.BASE || 'http://localhost:4185'
const results = {}

const browser = await chromium.launch()

async function openPage() {
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 860 }, deviceScaleFactor: 2 })
  const page = await ctx.newPage()
  await page.addInitScript(() => {
    localStorage.setItem('access_token', 'fake-token')
    localStorage.setItem('username', 'alice')
  })
  await page.goto(BASE, { waitUntil: 'networkidle' })
  return { ctx, page }
}

async function sendQuestion(page, text) {
  await page.locator('.input-bar__textarea').fill(text)
  await page.locator('.input-bar__send').click()
}

const readState = (page) =>
  page.evaluate(() => {
    const bubble = document.querySelector('.msg--assistant .md-body')
    return {
      stage: document.querySelector('.chat-box__stage')?.textContent?.trim() ?? null,
      answer: bubble?.textContent ?? '',
      sources: document.querySelectorAll('.source').length,
      sourcesSummary: document.querySelector('.sources__summary')?.textContent?.trim() ?? null,
      caret: !!document.querySelector('.msg__caret'),
      waiting: !!document.querySelector('.chat-box__waiting'),
      cancelled: !!document.querySelector('.chat-box__cancelled'),
      interrupted: !!document.querySelector('.chat-box__interrupted'),
      error: document.querySelector('.chat-box__error')?.textContent?.trim() ?? null,
      session: localStorage.getItem('chat_session_id'),
    }
  })

// ---- 正常流：逐字渲染 + 阶段 + 来源 + done ----
{
  const { ctx, page } = await openPage()
  await sendQuestion(page, '矩阵的秩是什么？')

  // 首字之前：空气泡 + 光标，等待区显示检索阶段
  await page.waitForTimeout(170)
  const beforeFirstToken = await readState(page)

  await page.waitForTimeout(780)
  const partial = await readState(page)
  await page.screenshot({ path: 'shots/20-t5-streaming.png' })

  await page.waitForTimeout(420)
  const later = await readState(page)

  await page.waitForFunction(() => !document.querySelector('.chat-box__waiting'), null, {
    timeout: 15000,
  })
  const finished = await readState(page)
  const chips = await page.locator('.msg__chips .chip').allInnerTexts()

  // 展开来源
  await page.locator('.sources__summary').click()
  await page.locator('.source__full summary').first().click()
  await page.screenshot({ path: 'shots/21-t5-sources.png' })

  results.streaming = {
    beforeFirstToken,
    partial,
    later,
    grewIncrementally:
      partial.answer.length > 0 &&
      later.answer.length > partial.answer.length &&
      partial.waiting &&
      finished.answer.length > later.answer.length,
    finished,
    chips,
    sourceTitles: await page.locator('.source__title').allInnerTexts(),
    sourceMeta: await page.locator('.source__meta').allInnerTexts(),
  }
  await ctx.close()
}

// ---- 用户取消：保留已生成内容，提示「已取消」，不报错 ----
{
  const { ctx, page } = await openPage()
  await sendQuestion(page, '请详细讲讲线性代数')

  await page.waitForTimeout(500)
  const beforeCancel = await readState(page)
  await page.locator('.input-bar__send--cancel').click()
  await page.waitForTimeout(400)
  const afterCancel = await readState(page)
  await page.screenshot({ path: 'shots/22-t5-cancelled.png' })

  results.cancel = {
    beforeCancel,
    afterCancel,
    keptContent: afterCancel.answer.length > 0,
  }
  await ctx.close()
}

// ---- 中途断流：内容保留 + 可重试提示 ----
{
  const { ctx, page } = await openPage()
  await sendQuestion(page, '模拟中断')

  await page.waitForTimeout(1500)
  const interrupted = await readState(page)
  await page.screenshot({ path: 'shots/23-t5-interrupted.png' })

  results.interrupted = interrupted
  await ctx.close()
}

// ---- error 帧：错误文案可见，已生成内容保留 ----
{
  const { ctx, page } = await openPage()
  await sendQuestion(page, '模拟错误')

  await page.waitForTimeout(2600)
  const errored = await readState(page)

  results.error = errored
  await ctx.close()
}

await browser.close()
console.log(JSON.stringify(results, null, 2))
