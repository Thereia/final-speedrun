import { chromium } from 'playwright'

/**
 * t10 浏览器验收：构建产物 + e2e/t10-server.mjs（假后端，真分块 SSE）。
 * 覆盖：去勾选/去类别、上传后出现在左栏、删除后列表即时更新、会话列表、
 * 历史消息加载、流式渲染与来源、刷新后回到同一笔记本/会话/消息。
 */
const BASE = process.env.BASE || 'http://localhost:4186'
const results = {}

const browser = await chromium.launch()

async function openPage(width = 1280) {
  const ctx = await browser.newContext({
    viewport: { width, height: 860 },
    deviceScaleFactor: 2,
  })
  const page = await ctx.newPage()
  await page.addInitScript(() => {
    localStorage.setItem('access_token', 'fake-token')
    localStorage.setItem('username', 'alice')
  })
  await page.goto(BASE, { waitUntil: 'networkidle' })
  return { ctx, page }
}

async function enterWorkspace(page) {
  await page.locator('[aria-label="打开笔记本 操作系统复习"]').click()
  await page.waitForSelector('.workspace')
  await page.waitForTimeout(500)
}

const streamRequests = []

// ---- 桌面：工作区各动作 ----
{
  const { ctx, page } = await openPage(1280)
  page.on('request', (request) => {
    if (request.url().includes('/chat/stream')) {
      streamRequests.push({
        url: request.url(),
        method: request.method(),
        body: request.postData(),
      })
    }
  })

  await page.waitForSelector('.notebook-card')
  await enterWorkspace(page)

  const initial = await page.evaluate(() => ({
    files: [...document.querySelectorAll('.file-panel__name')].map((el) => el.textContent.trim()),
    conversations: [...document.querySelectorAll('.conversation-list__item-title')].map((el) =>
      el.textContent.trim(),
    ),
    checkboxes: document.querySelectorAll('input[type=checkbox]').length,
    categorySelects: document.querySelectorAll('.file-panel select, .workspace select').length,
    hasChatBox: !!document.querySelector('.chat-box'),
    hasUpload: !!document.querySelector('input[type=file]'),
    storedNotebook: localStorage.getItem('notebook_active_id'),
  }))

  // 上传（没有类别可选）
  await page.setInputFiles('input[type=file]', {
    name: '新增课件-内存管理.pdf',
    mimeType: 'application/pdf',
    buffer: Buffer.from('%PDF-1.4 test'),
  })
  await page.waitForFunction(
    () => document.querySelectorAll('.file-panel__item').length === 3,
    null,
    { timeout: 10000 },
  )
  const afterUpload = await page.evaluate(() =>
    [...document.querySelectorAll('.file-panel__name')].map((el) => el.textContent.trim()),
  )

  // 删除一个文件（二次确认）
  page.on('dialog', (dialog) => dialog.accept())
  await page.locator('[aria-label="删除文件 os-ch4-死锁.pdf"]').click()
  await page.waitForFunction(
    () => ![...document.querySelectorAll('.file-panel__name')].some((el) =>
      el.textContent.includes('os-ch4-死锁.pdf'),
    ),
    null,
    { timeout: 10000 },
  )
  const afterDelete = await page.evaluate(() =>
    [...document.querySelectorAll('.file-panel__name')].map((el) => el.textContent.trim()),
  )
  await page.screenshot({ path: 'shots/29-t10-workspace.png' })

  // 发消息（真流式）
  await page.locator('.input-bar__textarea').fill('进程和线程的区别是什么？')
  await page.locator('.input-bar__send').click()

  await page.waitForTimeout(900)
  const partial = await page.evaluate(() => {
    const bubble = document.querySelector('.msg--assistant .md-body')
    return {
      answer: bubble?.textContent ?? '',
      waiting: !!document.querySelector('.chat-box__waiting'),
      stage: document.querySelector('.chat-box__stage')?.textContent?.trim() ?? null,
      sources: document.querySelectorAll('.source').length,
    }
  })
  await page.screenshot({ path: 'shots/30-t10-streaming.png' })

  await page.waitForFunction(() => !document.querySelector('.chat-box__waiting'), null, {
    timeout: 20000,
  })
  const finished = await page.evaluate(() => ({
    answer: document.querySelector('.msg--assistant .md-body')?.textContent ?? '',
    sourcesSummary: document.querySelector('.sources__summary')?.textContent?.trim() ?? null,
    chips: [...document.querySelectorAll('.msg__chips .chip')].map((el) => el.textContent.trim()),
    conversations: [...document.querySelectorAll('.conversation-list__item-title')].map((el) =>
      el.textContent.trim(),
    ),
    conversationId: localStorage.getItem('chat_conversation_id:nb-1'),
  }))

  // 点历史会话加载消息（选一条与刚才新会话不同的历史）
  const historyItem = page
    .locator('.conversation-list__item')
    .filter({ hasText: '死锁的四个条件' })
    .first()
  await historyItem.click()
  await page.waitForFunction(
    () => document.body.innerText.includes('死锁的四个必要条件？'),
    null,
    { timeout: 10000 },
  )
  const history = await page.evaluate(() => ({
    userMessage: document.body.innerText.includes('死锁的四个必要条件？'),
    assistantMessage: document.body.innerText.includes('互斥、占有并等待、不可抢占、循环等待'),
    activeConversation: localStorage.getItem('chat_conversation_id:nb-1'),
    ariaCurrent: document.querySelector('.conversation-list__item[aria-current="true"]')
      ?.textContent?.trim(),
  }))
  await page.screenshot({ path: 'shots/31-t10-history.png' })

  // 刷新后仍在工作区、同一会话、消息还在
  await page.reload({ waitUntil: 'networkidle' })
  await page.waitForTimeout(1200)
  const afterReload = await page.evaluate(() => ({
    inWorkspace: !!document.querySelector('.workspace'),
    notebookTitle: document.querySelector('.workspace__title')?.textContent?.trim() ?? null,
    hasHistoryMessage: document.body.innerText.includes('死锁的四个必要条件？'),
    conversationId: localStorage.getItem('chat_conversation_id:nb-1'),
    activeConversation: document.querySelector('.conversation-list__item[aria-current="true"]')
      ?.textContent?.trim(),
  }))

  results.desktop = {
    initial,
    upload: { afterUpload },
    delete: { afterDelete },
    stream: {
      requests: streamRequests,
      partial,
      finished,
      grewIncrementally: partial.answer.length > 0 && finished.answer.length > partial.answer.length,
    },
    history,
    afterReload,
  }
  await ctx.close()
}

// ---- 390px：工作区不横向溢出、没有勾选框 ----
{
  const { ctx, page } = await openPage(390)
  await page.waitForSelector('.notebook-card')
  await enterWorkspace(page)
  const overflow = await page.evaluate(() => ({
    scrollW: document.documentElement.scrollWidth,
    clientW: document.documentElement.clientWidth,
    checkboxes: document.querySelectorAll('input[type=checkbox]').length,
    hasFilePanel: !!document.querySelector('.file-panel'),
    hasConversationList: !!document.querySelector('.conversation-list'),
  }))
  await page.screenshot({ path: 'shots/32-t10-mobile.png' })
  results.mobile390 = {
    overflow,
    noHorizontalOverflow: overflow.scrollW <= overflow.clientW,
  }
  await ctx.close()
}

await browser.close()
console.log(JSON.stringify(results, null, 2))
