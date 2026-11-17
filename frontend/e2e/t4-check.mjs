import { chromium } from 'playwright'

/**
 * t4 的浏览器侧验证：直接跑构建产物 + 拦截 /api，不需要后端。
 * 覆盖：640/390 窄屏路径文字标签、顶栏无 session id、登出入口、删除二次确认与列表移除、上传提示 4s 消失。
 */
const BASE = process.env.BASE || 'http://localhost:4173'

const DOCS = {
  documents: [
    {
      document_id: 'd1',
      title: '线性代数课件第一章（矩阵与行列式）',
      category: '课件',
      doc_type: 'pdf',
      chunk_count: 12,
      created_at: null,
    },
    {
      document_id: 'd2',
      title: '2024 期中试卷',
      category: '试卷',
      doc_type: 'docx',
      chunk_count: 5,
      created_at: null,
    },
  ],
  total: 2,
}

const browser = await chromium.launch()
const results = {}

/**
 * 单一 /api 路由，按方法与路径分发——Playwright 后注册的路由优先，
 * 多个重叠 pattern 会让 list 被兜底路由吃掉，这里统一处理。
 */
async function newPage(width, state = {}) {
  const ctx = await browser.newContext({ viewport: { width, height: 800 }, deviceScaleFactor: 2 })
  const page = await ctx.newPage()
  await page.addInitScript(() => {
    localStorage.setItem('access_token', 'fake-token')
    localStorage.setItem('username', 'alice')
    localStorage.setItem('chat_session_id', 'f7cfa05d-1111-2222-3333-444455556666')
  })

  await page.route('**/api/**', (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname

    if (path.endsWith('/documents/list')) {
      state.listCalls = (state.listCalls ?? 0) + 1
      return route.fulfill({ json: DOCS })
    }
    if (path.includes('/documents/upload')) {
      state.uploadCalls = (state.uploadCalls ?? 0) + 1
      if (state.uploadFails) {
        return route.fulfill({
          status: 500,
          json: { code: 500, message: '解析失败：文件已损坏', trace_id: 't-1' },
        })
      }
      return route.fulfill({ json: { document_id: 'd3', title: '上传测试课件', chunks: 4 } })
    }
    if (request.method() === 'DELETE' && path.includes('/documents/')) {
      state.deleteCalls = (state.deleteCalls ?? 0) + 1
      state.deletedIds = [...(state.deletedIds ?? []), path.split('/').pop()]
      return route.fulfill({ status: 204, body: '' })
    }
    return route.fulfill({ json: {} })
  })

  await page.goto(BASE, { waitUntil: 'networkidle' })
  return { ctx, page }
}

// ---- 640px：路径按钮必须仍带文字标签，且顶栏无 session id ----
{
  const { ctx, page } = await newPage(640)
  await page.waitForTimeout(300)
  results.narrow640 = await page.evaluate(() => ({
    labels: [...document.querySelectorAll('.path-toggle__label')].map((el) => ({
      text: el.textContent.trim(),
      display: getComputedStyle(el).display,
      visible: el.getBoundingClientRect().width > 0,
    })),
    hasSessionText: document.body.innerText.includes('会话'),
    hasSessionBadge: !!document.querySelector('.chat-box__session'),
    hasLogout: !!document.querySelector('.home__logout'),
    deleteButtons: document.querySelectorAll('.doc-row__delete').length,
    scrollW: document.documentElement.scrollWidth,
    clientW: document.documentElement.clientWidth,
  }))
  await page.screenshot({ path: 'shots/16-t4-640.png' })
  await ctx.close()
}

// ---- 390px：更窄的移动端仍保留文字标签 + 顶栏布局 ----
{
  const { ctx, page } = await newPage(390)
  await page.waitForTimeout(300)
  results.mobile390 = await page.evaluate(() => ({
    labels: [...document.querySelectorAll('.path-toggle__label')].map((el) => ({
      text: el.textContent.trim(),
      visible: el.getBoundingClientRect().width > 0,
    })),
    hasLogout: !!document.querySelector('.home__logout'),
    scrollW: document.documentElement.scrollWidth,
    clientW: document.documentElement.clientWidth,
  }))
  await page.screenshot({ path: 'shots/17-t4-390.png' })
  await ctx.close()
}

// ---- 删除：二次确认后列表移除，且不重新拉列表 ----
{
  const state = {}
  const { ctx, page } = await newPage(900, state)

  const listCallsBefore = state.listCalls
  const dialogMessages = []
  page.on('dialog', async (dialog) => {
    dialogMessages.push(dialog.message())
    await dialog.accept()
  })

  const before = await page.locator('.doc-list__item').count()
  await page.locator('[aria-label="删除 2024 期中试卷"]').click()
  await page.waitForTimeout(400)
  const after = await page.locator('.doc-list__item').count()
  const titles = await page.locator('.doc-row__title').allInnerTexts()

  results.deleteFlow = {
    before,
    after,
    titles,
    deleteCalls: state.deleteCalls,
    deletedIds: state.deletedIds,
    listCallsBefore,
    listCallsAfter: state.listCalls,
    dialogMessages,
  }
  await page.screenshot({ path: 'shots/18-t4-after-delete.png' })
  await ctx.close()
}

// ---- 上传提示 4 秒后消失 ----
{
  const state = {}
  const { ctx, page } = await newPage(900, state)

  await page.setInputFiles('input[type=file]', {
    name: '上传测试课件.pdf',
    mimeType: 'application/pdf',
    buffer: Buffer.from('%PDF-1.4 test'),
  })
  await page.waitForTimeout(600)
  const shown = await page.locator('.upload-zone__feedback').innerText().catch(() => null)
  await page.waitForTimeout(4200)
  const countAfter4s = await page.locator('.upload-zone__feedback').count()

  results.uploadFeedback = { shown, countAfter4s, uploadCalls: state.uploadCalls }
  await ctx.close()
}

// ---- 登出：点顶栏退出后回登录页，token 清空 ----
{
  const { ctx, page } = await newPage(900)
  await page.locator('.home__logout').click()
  await page.waitForTimeout(300)
  results.logout = {
    loginVisible: (await page.locator('.login__form').count()) === 1,
    token: await page.evaluate(() => localStorage.getItem('access_token')),
    session: await page.evaluate(() => localStorage.getItem('chat_session_id')),
  }
  await page.screenshot({ path: 'shots/19-t4-login.png' })
  await ctx.close()
}

await browser.close()
console.log(JSON.stringify(results, null, 2))
