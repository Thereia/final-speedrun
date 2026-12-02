// 模型设置面板的浏览器验证：真实 Chromium + 契约路由（不连后端、不调模型）
//
// 用法：
//   cd frontend && npx vite --port 5190 &
//   BASE_URL=http://localhost:5190 node e2e/model-settings-verify.mjs
// 截图输出到 e2e/shots/model-settings/
//
// 为什么用契约路由：这一单改的是界面与接口形状，不需要真模型；真链路由
// backend 的 test_model_settings / test_app_settings_db 守着。
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.env.BASE_URL ?? 'http://localhost:5190'
const SHOT_DIR = 'e2e/shots/model-settings'
mkdirSync(SHOT_DIR, { recursive: true })

const isApi = (u) => u.pathname.startsWith('/api/')

/** 后端返回的笔记本摘要形状；字段缺一个都可能让列表渲染崩掉 */
function notebook(id, title) {
  const now = new Date(0).toISOString()
  return {
    notebook_id: id,
    title,
    created_at: now,
    updated_at: now,
    last_message_at: null,
    file_count: 0,
    message_count: 0,
    is_pinned: false,
    is_archived: false,
  }
}

let failures = 0
function report(label, ok, extra = '') {
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${label}${extra ? '  ' + extra : ''}`)
  if (!ok) {
    failures += 1
    process.exitCode = 1
  }
}

/** 服务端状态：一开始两条链路都没配 */
const state = {
  chat: false,
  embedding: false,
}
const puts = []

function view() {
  const field = (name, configured, hint = '') => ({
    label: name,
    configured,
    source: configured ? 'app_settings' : null,
    hint: configured ? hint : '',
  })
  const ready = state.chat && state.embedding
  return {
    fields: {
      chat_base_url: { ...field('大模型接口地址', true), hint: 'https://opencode.ai/zen/go/v1', source: 'env' },
      chat_api_key: field('大模型 API Key', state.chat, '****1234'),
      chat_model: { ...field('大模型名称', true), hint: 'deepseek-v4.1-flash', source: 'env' },
      chat_vision_model: field('视觉模型名称（可选）', false),
      zhipu_api_key: field('向量化 API Key（智谱）', state.embedding, '****5678'),
    },
    chat_ready: state.chat,
    embedding_ready: state.embedding,
    ready,
  }
}

const browser = await chromium.launch()
const page = await browser.newPage({ viewport: { width: 1280, height: 820 } })

const errors = []
page.on('console', (m) => {
  if (m.type() === 'error') {
    errors.push(m.text())
  }
})

// 只拦 /api/：用谓词而不是 glob，glob 会把 Vite 的 /src/api/*.ts 模块一起拦掉
await page.route(isApi, async (route) => {
  const url = new URL(route.request().url())
  const path = url.pathname

  if (path === '/api/runtime') {
    return route.fulfill({ json: { auth_enabled: false, username: 'local' } })
  }
  if (path === '/api/settings/models') {
    if (route.request().method() === 'PUT') {
      const body = route.request().postDataJSON() ?? {}
      puts.push(body)
      if ('chat_api_key' in body) {
        state.chat = Boolean(body.chat_api_key)
      }
      if ('zhipu_api_key' in body) {
        state.embedding = Boolean(body.zhipu_api_key)
      }
    }
    return route.fulfill({ json: view() })
  }
  if (path === '/api/notebooks') {
    // 空列表会触发 AppShell 的「自动建一本」，所以 POST 也要给一个像样的摘要；
    // 给不全的话 NotebookList 会在渲染期炸掉，界面根本到不了设置面板。
    if (route.request().method() === 'POST') {
      return route.fulfill({ json: notebook('nb-1', '我的笔记本') })
    }
    return route.fulfill({ json: { notebooks: [notebook('nb-1', '我的笔记本')] } })
  }
  if (path.startsWith('/api/notebooks/') && path.endsWith('/messages')) {
    return route.fulfill({ json: { messages: [] } })
  }
  if (path.startsWith('/api/notebooks/')) {
    return route.fulfill({ json: { ...notebook('nb-1', '我的笔记本'), files: [] } })
  }
  return route.fulfill({ json: {} })
})

await page.goto(`${BASE}/`, { waitUntil: 'domcontentloaded' })

// 1) 未配置时的提示条
const banner = page.locator('.shell__setup')
await banner.waitFor({ state: 'visible', timeout: 10000 })
report(
  '未配置时顶栏出现提示条',
  (await banner.innerText()).includes('还没填模型 key'),
)
await page.screenshot({ path: `${SHOT_DIR}/01-banner.png` })

// 2) 从提示条打开面板
await page.getByRole('button', { name: '现在去填' }).click()
const panel = page.getByRole('dialog', { name: '模型设置' })
await panel.waitFor({ state: 'visible', timeout: 5000 })
report('面板能打开', await panel.isVisible())

// 3) 两组配置分开显示（等异步状态读完再取文本，否则拿到的是「读取中…」）
await panel.getByRole('heading', { name: '大模型' }).waitFor({ timeout: 5000 })
const text = await panel.innerText()
report('面板里有「大模型」分组', text.includes('大模型'))
report('面板里有「向量化」分组', text.includes('向量化'))
report('未配置时两个分组都标未配置', (text.match(/未配置/g) ?? []).length >= 2)
await page.screenshot({ path: `${SHOT_DIR}/02-dialog-empty.png` })

// 4) 填两把 key 并保存
const inputs = panel.locator('input')
await inputs.nth(2).fill('sk-ui-test-1234') // chat_api_key
await inputs.nth(3).fill('zp-ui-test-5678') // zhipu_api_key
await page.screenshot({ path: `${SHOT_DIR}/03-dialog-filled.png` })
await panel.getByRole('button', { name: '保存' }).click()

await page.waitForFunction(
  () => document.querySelector('.settings__saved') !== null,
  undefined,
  { timeout: 5000 },
)
report('保存后提示「已保存」', (await panel.innerText()).includes('已保存'))

// 5) 只提交填了的字段（留空 = 不改）
const lastPut = puts.at(-1) ?? {}
report(
  '只提交填了的字段',
  Object.keys(lastPut).sort().join(',') === 'chat_api_key,zhipu_api_key',
  JSON.stringify(Object.keys(lastPut)),
)

// 6) 保存后分组变成「已配置」
report('保存后出现「已配置」', (await panel.innerText()).includes('已配置'))
await page.screenshot({ path: `${SHOT_DIR}/04-dialog-saved.png` })

// 7) 关掉面板，提示条消失
// 弹层里有两个「关闭」：右上角的 × 和底部的按钮，这里点底部那个
await panel.locator('.settings__foot').getByRole('button', { name: '关闭' }).click()
await page.waitForFunction(
  () => document.querySelector('.shell__setup') === null,
  undefined,
  { timeout: 5000 },
)
report('配齐后提示条消失', true)
await page.screenshot({ path: `${SHOT_DIR}/05-no-banner.png` })

// 8) 菜单里也有入口
await page.locator('.account__trigger').click()
const menuItem = page.getByRole('button', { name: '模型设置' })
report('账户菜单里有「模型设置」', await menuItem.isVisible())
await page.screenshot({ path: `${SHOT_DIR}/06-menu.png` })

// 9) 页面上不该出现明文 key
const body = await page.content()
report('页面源码里没有明文 key', !body.includes('sk-ui-test-1234') && !body.includes('zp-ui-test-5678'))

report('没有未预期的 console error', errors.length === 0, errors.slice(0, 2).join(' | '))

await browser.close()
console.log(failures === 0 ? '\n全部通过' : `\n${failures} 项失败`)
