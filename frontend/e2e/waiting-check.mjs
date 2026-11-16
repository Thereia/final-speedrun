/** 模拟慢请求：验证等待计时、取消按钮、取消后的提示。 */
import { chromium } from 'playwright'

const BASE = 'http://localhost:5173'
const TOKENS = { access_token: 'a.b.c', refresh_token: 'r.r.r', token_type: 'bearer' }
const DOCS = {
  documents: [
    {
      document_id: 'doc-1',
      title: 'os-ch3-scheduling',
      doc_type: 'docx',
      category: '课件',
      chunk_count: 3,
      created_at: '2026-11-16T10:00:00',
    },
  ],
  total: 1,
}

const main = async () => {
  const b = await chromium.launch()
  const ctx = await b.newContext({ viewport: { width: 1440, height: 900 } })
  const p = await ctx.newPage()

  await p.route(
    (u) => new URL(u).pathname.startsWith('/api/'),
    async (route) => {
      const url = route.request().url()
      const json = (body) =>
        route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) })

      if (url.includes('/api/auth/')) return json(TOKENS)
      if (url.includes('/api/documents/list')) return json(DOCS)
      if (url.includes('/api/preferences')) return json({ user_id: 'demo' })
      if (url.includes('/api/chat')) {
        // 故意拖 30 秒，模拟后端 5~6 次串行 LLM 的真实耗时
        await new Promise((r) => setTimeout(r, 30000))
        return json({
          session_id: 'slow-session',
          response: '迟到的答案',
          knowledge_points: [],
          selected_tools: [],
        }).catch(() => {})
      }
      return json({})
    },
  )

  await p.goto(BASE, { waitUntil: 'networkidle' })
  await p.locator('input[type=text]').fill('demo')
  await p.locator('input[type=password]').fill('Test12345')
  await p.locator('.login__submit').click()
  await p.waitForTimeout(2000)

  await p.locator('textarea').fill('慢请求测试')
  await p.locator('.input-bar__send').click()

  await p.waitForTimeout(6000)
  await p.screenshot({ path: 'shots/14-waiting.png' })
  const waitingText = await p.innerText('[role=status]').catch(() => '(无)')
  console.log('等待态文案:', waitingText.replace(/\n+/g, ' '))

  const cancelBtn = p.getByRole('button', { name: '取消' })
  console.log('有取消按钮:', (await cancelBtn.count()) > 0)

  await cancelBtn.click()
  await p.waitForTimeout(1500)
  await p.screenshot({ path: 'shots/15-cancelled.png' })
  const afterCancel = await p.innerText('body')
  console.log('取消后提示出现:', afterCancel.includes('已取消'))
  console.log('取消后按钮恢复:', (await p.getByRole('button', { name: '发送' }).count()) > 0)

  await b.close()
}

main().catch((e) => {
  console.error('失败:', e.message)
  process.exit(1)
})
