import fs from 'node:fs'
import path from 'node:path'
import {
  BASE,
  DATA_DIR,
  call,
  describe,
  launch,
  record,
  register,
  saveJson,
  shot,
  sleep,
  uiLogin,
  readStream,
} from './review-adversarial-lib.mjs'

/**
 * 0 号脚本：建档（两个账号 + 各自的笔记本），并把一次真实问答的耗时量出来，
 * 后面判断「慢」和「坏」都用这个基线。
 */
const PASSWORD = 'QaAdvTest#2026'
const stamp = new Date().toISOString().replace(/[-:TZ.]/g, '').slice(0, 14)
const userA = `qaadv_a_${stamp}`
const userB = `qaadv_b_${stamp}`

const a = await register(userA, PASSWORD)
const b = await register(userB, PASSWORD)
console.log('registered A/B:', a.username, b.username)

const nbA = await call('POST', '/notebooks', { token: a.access_token, body: { title: 'QA-A-主笔记本' } })
const nbB = await call('POST', '/notebooks', { token: b.access_token, body: { title: 'QA-B-私密笔记本' } })
console.log('notebooks:', describe(nbA), '|', describe(nbB))

const state = {
  password: PASSWORD,
  userA: { username: userA, access_token: a.access_token, refresh_token: a.refresh_token },
  userB: { username: userB, access_token: b.access_token, refresh_token: b.refresh_token },
  notebooks: {
    A: nbA.json?.notebook_id,
    B: nbB.json?.notebook_id,
  },
}
saveJson('setup.json', state)

// 基线：不带文件问一句最短的话，量首帧/首 token/总耗时
const stream = await readStream(a.access_token, state.notebooks.A, { message: '1+1 等于几？只回答数字。', learning_path: 'C' }, { maxMs: 90000 })
console.log('baseline stream:', JSON.stringify({
  status: stream.status,
  frames: stream.frameNames,
  firstByteMs: stream.firstByteMs,
  firstTokenMs: stream.firstTokenMs,
  ms: stream.ms,
  aborted: stream.aborted,
}))
record('ok', 'baseline-chat-latency', {
  title: `基线问答：首帧 ${stream.firstByteMs}ms / 首 token ${stream.firstTokenMs}ms / 总 ${stream.ms}ms`,
  detail: stream.frameNames,
  severity: 'info',
})
if (stream.errorText) console.log('stream errorText:', stream.errorText)

// 保存后续脚本可复用的会话 id 与一次成功的 assistant 文本（用于检查渲染）
const doneFrame = stream.frames.find((f) => f.event === 'done')
if (doneFrame) {
  state.baselineConversationId = doneFrame.data?.conversation_id
  saveJson('setup.json', state)
}

// UI 侧确认能登录（后面 UI 脚本直接复用 storageState 太脆，这里只验证一轮）
const { browser, ctx, page, log } = await launch()
let uiOk = false
try {
  await uiLogin(page, userA, PASSWORD)
  await shot(page, '00-home-after-login')
  uiOk = true
} catch (e) {
  console.log('UI login failed:', String(e).slice(0, 300))
  await shot(page, '00-home-login-failed')
}
record(uiOk ? 'ok' : 'unconfirmed', 'baseline-ui-login', {
  title: uiOk ? '浏览器登录 + 首页加载正常' : '浏览器登录未完成（见截图）',
  severity: 'info',
  detail: { url: page.url(), console: log.console.slice(0, 5), net: log.net.slice(0, 5) },
})
await browser.close()

console.log('SETUP_STATE', JSON.stringify(state, null, 2))
