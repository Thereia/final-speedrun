/**
 * 不依赖后端：拦截 /api 全部请求，直接喂一份含 LaTeX 的回答，验证公式渲染。
 */
import { chromium } from 'playwright'

const BASE = 'http://localhost:5173'

const USER = { username: 'demo', is_active: true }
const TOKENS = {
  access_token: 'fake.access.token',
  refresh_token: 'fake.refresh.token',
  token_type: 'bearer',
}

const DOCS = {
  documents: [
    {
      document_id: '11111111-1111-1111-1111-111111111111',
      title: 'os-ch3-scheduling',
      doc_type: 'docx',
      category: '课件',
      chunk_count: 3,
      created_at: '2026-11-16T10:00:00',
    },
  ],
  total: 1,
}

const ANSWER = `**时间片轮转（RR）** 的最坏响应时间按如下估算。

行内公式：就绪进程数为 \\(n\\)、时间片为 \\(q\\) 时，最坏等待约为 \\((n-1)\\cdot q\\)。

独立公式：

\\[ R_{\\text{worst}} \\approx (n-1)\\cdot q \\]

再给一个带分数的例子：

\\[ \\bar{T} = \\frac{1}{n}\\sum_{i=1}^{n} T_i \\]

美元写法也支持：\\(n=5,\\ q=10\\text{ms}\\) 时最坏约 \\(40\\text{ms}\\)。

| 进程数 n | 时间片 q | 最坏响应 |
|---|---|---|
| 3 | 4ms | 8ms |
| 5 | 10ms | 40ms |

代码里的金额不该变公式：\`$100\` 元。`

const main = async () => {
  const b = await chromium.launch()
  const ctx = await b.newContext({ viewport: { width: 1440, height: 900 } })
  const p = await ctx.newPage()
  const errs = []
  p.on('pageerror', (e) => errs.push(e.message.slice(0, 150)))

  // 只拦截真正的 /api/* 接口；不能用 '**/api/**'，那会把 vite 的 /src/api/*.ts 模块也拦掉
  await p.route(
    (u) => new URL(u).pathname.startsWith('/api/'),
    async (route) => {
    const url = route.request().url()
    const json = (body) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) })

    if (url.includes('/api/auth/login')) return json(TOKENS)
    if (url.includes('/api/auth/register')) return json(TOKENS)
    if (url.includes('/api/documents/list')) return json(DOCS)
    if (url.includes('/api/preferences')) return json({ user_id: 'demo' })
    if (url.includes('/api/chat')) {
      return json({
        session_id: 'demo-session-1234',
        response: ANSWER,
        knowledge_points: ['RR 最坏响应时间 (n-1)q'],
        selected_tools: ['knowledge_explainer'],
      })
    }
      return json({})
    },
  )

  await p.goto(BASE, { waitUntil: 'networkidle' })
  await p.locator('input[type=text]').fill('demo')
  await p.locator('input[type=password]').fill('Test12345')
  await p.locator('.login__submit').click()
  await p.waitForTimeout(2500)

  const boxes = p.locator('input[type=checkbox]')
  if ((await boxes.count()) > 0) await boxes.first().check()

  await p.locator('textarea').fill('时间片轮转的最坏响应时间怎么算？要公式和例子')
  await p.locator('.input-bar__send').click()
  await p.waitForTimeout(4000)

  await p.screenshot({ path: 'shots/13-katex.png' })

  const stats = await p.evaluate(() => ({
    inline: document.querySelectorAll('.katex:not(.katex-display)').length,
    display: document.querySelectorAll('.katex-display').length,
    rawLatex: (document.body.innerText.match(/\\\\[()\[\]]|\\\\(frac|text|approx|cdot)/g) || []).length,
    tables: document.querySelectorAll('table').length,
  }))
  console.log('渲染统计:', stats)
  console.log('失败原因:', errs.length ? errs : '无')
  await b.close()
}

main().catch((e) => {
  console.error('失败:', e.message)
  process.exit(1)
})
