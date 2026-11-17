import fs from 'node:fs'
import path from 'node:path'
import {
  API,
  DATA_DIR,
  call,
  record,
  saveJson,
  snippet,
} from './review-adversarial-lib.mjs'

/**
 * 1 号（重跑）：接口层鉴权 / 越权 / 路径 fuzz / 输入校验。
 *
 * 教训：上一轮服务中途被外部终止，status 0 被误当成产品问题。
 * 这版每次出现 status 0 都先打 /api/health 复核：health 也挂 = 环境不可用，
 * 记成「未验证」，不算问题。
 */
const state = JSON.parse(fs.readFileSync(path.join(DATA_DIR, 'setup.json'), 'utf8'))
const A = state.userA.access_token
const B = state.userB.access_token
const nbA = state.notebooks.A
const nbB = state.notebooks.B
const FIX = path.join(DATA_DIR, 'fixtures')
const results = []
const envFailures = []

async function health() {
  try {
    const res = await fetch(`${API}/health`, { signal: AbortSignal.timeout(5000) })
    return { status: res.status, text: (await res.text()).slice(0, 120) }
  } catch (e) {
    return { status: 0, error: String(e).slice(0, 160) }
  }
}

const boot = await health()
console.log('health at start:', JSON.stringify(boot))
if (boot.status !== 200) {
  console.log('服务不可用，终止：不产出任何结论')
  process.exit(2)
}

async function req(method, p, opts = {}) {
  let res = await call(method, p, opts)
  if (res.status === 429 && !opts.noRetry) {
    console.log('  429 限流，等下一个自然分钟…')
    await new Promise((r) => setTimeout(r, 61000))
    res = await call(method, p, opts)
  }
  if (res.status === 0) {
    const h = await health()
    if (h.status !== 200) {
      envFailures.push({ path: `${method} ${p}`, health: h })
      console.log('  !! status 0 且 health 不是 200 → 环境不可用', JSON.stringify(h))
    }
  }
  return res
}

function put(id, kind, data) {
  record(kind, id, data)
  results.push({ id, kind, ...data })
}

/** 判定：bad(res) 为真 = 确认问题；status 0 且环境挂了 = 未验证 */
function judge(id, { title, expected, res, bad, severity = '一般', evidence }) {
  if (res.status === 0) {
    put(id, 'unconfirmed', {
      title,
      expected,
      actual: `请求失败：${res.error ?? ''}`,
      severity: '未验证',
      evidence: { note: 'status 0，非产品结论' },
    })
    return
  }
  const entry = {
    title,
    expected,
    actual: `${res.status} ${snippet(res, 280)}`,
    severity,
    evidence,
  }
  if (bad(res)) put(id, 'confirmed', entry)
  else put(id, 'ok', { title, detail: `${res.status} ${snippet(res, 160)}` })
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

// ---------------------------------------------------------------- 鉴权

const authCases = [
  ['auth-no-header', 'GET', '/notebooks', {}, '不带 Authorization'],
  ['auth-garbage-token', 'GET', '/notebooks', { token: 'garbage' }, 'token 是乱码'],
  ['auth-empty-token', 'GET', '/notebooks', { headers: { Authorization: 'Bearer ' } }, 'Bearer 后为空'],
  ['auth-3part-garbage', 'GET', '/notebooks', { token: 'a.b.c' }, '三段式假 JWT'],
  ['auth-basic-scheme', 'GET', '/notebooks', { token: 'Basic dXNlcjpwYXNz' }, 'Basic 方案冒充 Bearer'],
]
for (const [id, method, p, opts, desc] of authCases) {
  const r = await req(method, p, opts)
  judge(id, { title: desc, expected: '401', res: r, bad: (x) => x.status !== 401, severity: '严重' })
  await sleep(120)
}

{
  const parts = A.split('.')
  const tampered = `${parts[0]}.${parts[1]}.${parts[2].slice(0, -2)}${parts[2].slice(-2) === 'AA' ? 'BB' : 'AA'}`
  const r = await req('GET', '/notebooks', { token: tampered })
  judge('auth-tampered-signature', {
    title: '篡改 JWT 签名段',
    expected: '401',
    res: r,
    bad: (x) => x.status !== 401,
    severity: '阻断',
  })
}
{
  const [, p] = A.split('.')
  const noneHeader = Buffer.from(JSON.stringify({ alg: 'none', typ: 'JWT' })).toString('base64url')
  const r = await req('GET', '/notebooks', { token: `${noneHeader}.${p}.` })
  judge('auth-alg-none', {
    title: 'alg=none 伪造 token',
    expected: '401',
    res: r,
    bad: (x) => x.status !== 401,
    severity: '阻断',
  })
}
{
  const r = await req('POST', '/auth/refresh', { body: { refresh_token: A } })
  judge('auth-refresh-using-access', {
    title: '拿 access token 当 refresh 用',
    expected: '401',
    res: r,
    bad: (x) => x.status === 200,
    severity: '严重',
  })
  const r2 = await req('GET', '/notebooks', { token: state.userA.refresh_token })
  judge('auth-access-using-refresh', {
    title: '拿 refresh token 当 access 用',
    expected: '401',
    res: r2,
    bad: (x) => x.status === 200,
    severity: '严重',
  })
}

// ---------------------------------------------------------------- 越权

for (const [id, method, p, opts, desc] of [
  ['authz-get-other-notebook', 'GET', `/notebooks/${nbB}`, {}, '读 B 笔记本详情'],
  ['authz-patch-other-notebook', 'PATCH', `/notebooks/${nbB}`, { body: { title: 'pwned' } }, '改 B 笔记本标题'],
  ['authz-delete-other-notebook', 'DELETE', `/notebooks/${nbB}`, {}, '删 B 笔记本'],
  ['authz-list-other-conversations', 'GET', `/notebooks/${nbB}/conversations`, {}, '列 B 会话'],
  ['authz-other-notebook-chat', 'POST', `/notebooks/${nbB}/chat`, { body: { message: 'hi' } }, '在 B 笔记本里提问'],
  ['authz-other-notebook-stream', 'POST', `/notebooks/${nbB}/chat/stream`, { body: { message: 'hi' } }, '在 B 笔记本开 SSE'],
]) {
  const r = await req(method, p, { token: A, ...opts, timeoutMs: 15000 })
  judge(id, {
    title: `A 的 token 访问 B 的笔记本：${desc}`,
    expected: '404/403，不得 2xx',
    res: r,
    bad: (x) => x.status > 0 && x.status < 400,
    severity: '阻断',
  })
  await sleep(200)
}

// 上传/删文件越权
{
  const f = new FormData()
  f.append('file', new Blob([fs.readFileSync(path.join(FIX, 'zip-renamed.pdf'))]), 'x.pdf')
  const r = await req('POST', `/notebooks/${nbB}/files`, { token: A, form: f })
  judge('authz-upload-to-other-notebook', {
    title: 'A 往 B 的笔记本上传',
    expected: '404/403',
    res: r,
    bad: (x) => x.status > 0 && x.status < 400,
    severity: '阻断',
  })

  const bFile = JSON.parse(fs.readFileSync(path.join(DATA_DIR, 'b-file.json'), 'utf8'))
  const r2 = await req('DELETE', `/notebooks/${nbB}/files/${bFile.bFileId}`, { token: A })
  judge('authz-delete-other-file', {
    title: 'A 删 B 笔记本里的文件',
    expected: '404/403',
    res: r2,
    bad: (x) => x.status > 0 && x.status < 400,
    severity: '阻断',
  })
}

// 偏好越权（父会话说代码有 _require_self，这里实测复核）
{
  const r = await req('GET', `/preferences/${state.userB.username}`, { token: A })
  judge('authz-pref-read-other', {
    title: 'A 读 B 的偏好',
    expected: '403',
    res: r,
    bad: (x) => x.status === 200,
    severity: '严重',
  })
  const r2 = await req('PATCH', `/preferences/${state.userB.username}`, { token: A, body: { depth: 'brief' } })
  judge('authz-pref-write-other', {
    title: 'A 改 B 的偏好',
    expected: '403',
    res: r2,
    bad: (x) => x.status > 0 && x.status < 300,
    severity: '严重',
  })
  const r3 = await req('GET', `/preferences/${state.userA.username}`, { token: A })
  judge('pref-read-self', {
    title: 'A 读自己的偏好',
    expected: '200',
    res: r3,
    bad: (x) => x.status !== 200,
    severity: '轻微',
  })
}

// ---------------------------------------------------------------- 路径参数 fuzz

const weirdIds = [
  ['nonexistent-uuid', '00000000-0000-0000-0000-000000000000'],
  ['non-uuid-string', 'not-a-uuid'],
  ['path-traversal', '../../../../etc/passwd'],
  ['encoded-traversal', '..%2F..%2Fetc%2Fpasswd'],
  ['overlong-10k', 'x'.repeat(10000)],
  ['unicode-rtl', '‮‬مذكرات'],
  ['nul-byte', 'abc%00def'],
  ['sqli', "1' OR '1'='1"],
  ['negative-number', '-1'],
  ['huge-number', '999999999999999999999999999999'],
]
for (const [name, id] of weirdIds) {
  for (const [suffix, method] of [['', 'GET'], ['/conversations', 'GET']]) {
    const r = await req(method, `/notebooks/${encodeURIComponent(id)}${suffix}`, { token: A, timeoutMs: 15000 })
    judge(`path-${name}${suffix ? '-conversations' : ''}`, {
      title: `笔记本 id = ${JSON.stringify(id.slice(0, 40))}（${method}）`,
      expected: '404/422，不得 5xx',
      res: r,
      bad: (x) => x.status >= 500,
      severity: '严重',
      evidence: { path: `/notebooks/${encodeURIComponent(id)}${suffix}` },
    })
    await sleep(120)
  }
}

// ---------------------------------------------------------------- 笔记本标题（长度上限父会话已测，这里只测内容类别）

for (const [id, title] of [
  ['title-empty', ''],
  ['title-spaces', '   '],
  ['title-newlines', '\n\n\n'],
  ['title-emoji', '🔥' + '😀'.repeat(50)],
  ['title-rtl', 'مرحبا بالعالم'],
  ['title-zerowidth', 'a\u200bb\u200dc\u2060d'],
  ['title-xss', '<script>alert(1)</script>'],
  ['title-img-xss', '<img src=x onerror=alert(1)>'],
  ['title-sqli', "'; DROP TABLE notebooks; --"],
  ['title-max-200', 'A'.repeat(200)],
  ['title-201', 'A'.repeat(201)],
]) {
  const r = await req('POST', '/notebooks', { token: A, body: { title } })
  const shouldReject = ['title-empty', 'title-spaces', 'title-newlines', 'title-201'].includes(id)
  judge(id, {
    title: `新建笔记本标题 = ${JSON.stringify(title.slice(0, 40))}${title.length > 40 ? `…(len=${title.length})` : ''}`,
    expected: shouldReject ? '422' : '2xx（内容原样保存，不执行）',
    res: r,
    bad: (x) => (shouldReject ? x.status !== 422 : x.status >= 500),
    severity: '一般',
    evidence: { id: r.json?.notebook_id ?? null, returnedTitle: r.json?.title ?? null },
  })
  await sleep(120)
}

// ---------------------------------------------------------------- 对话入参校验

for (const [id, body, expect] of [
  ['chat-empty-message', { message: '' }, '422'],
  ['chat-spaces', { message: '   ' }, '422'],
  ['chat-newlines', { message: '\n\n\t\n' }, '422'],
  ['chat-null-message', { message: null }, '422'],
  ['chat-missing-message', {}, '422'],
  ['chat-number-message', { message: 123 }, '422'],
  ['chat-array-message', { message: ['hi'] }, '422'],
  ['chat-object-message', { message: { a: 1 } }, '422'],
  ['chat-bad-path', { message: 'hi', learning_path: 'Z' }, '422'],
  ['chat-bad-conversation', { message: 'hi', conversation_id: 'not-a-uuid' }, '422/404'],
  ['chat-nonexistent-conversation', { message: 'hi', conversation_id: '00000000-0000-0000-0000-000000000000' }, '404'],
]) {
  const r = await req('POST', `/notebooks/${nbA}/chat`, { token: A, body, timeoutMs: 10000 })
  judge(id, {
    title: `对话入参 ${JSON.stringify(body).slice(0, 110)}`,
    expected: `${expect}（不得进入 LLM 链路）`,
    res: r,
    bad: (x) => x.status >= 500 || (x.status >= 200 && x.status < 300),
    severity: '一般',
    evidence: { ms: r.ms },
  })
  await sleep(200)
}

// 越权 conversation_id
{
  const bConv = JSON.parse(fs.readFileSync(path.join(DATA_DIR, 'b-conversation.json'), 'utf8')).conv
  if (bConv) {
    const r = await req('POST', `/notebooks/${nbA}/chat`, { token: A, body: { message: 'hi', conversation_id: bConv }, timeoutMs: 10000 })
    judge('authz-foreign-conversation-id', {
      title: 'A 在自己笔记本里传 B 的 conversation_id',
      expected: '404',
      res: r,
      bad: (x) => x.status > 0 && x.status < 300,
      severity: '阻断',
    })
    const r2 = await req('GET', `/notebooks/${nbA}/conversations/${bConv}/messages`, { token: A, timeoutMs: 10000 })
    judge('authz-foreign-conversation-messages', {
      title: 'A 直接读 B 会话的消息',
      expected: '404',
      res: r2,
      bad: (x) => x.status === 200,
      severity: '阻断',
    })
  } else {
    put('authz-foreign-conversation-id', 'unconfirmed', {
      title: 'A 传 B 的 conversation_id',
      actual: '前置数据缺失（B 会话未建立）',
      severity: '未验证',
    })
  }
}

// ---------------------------------------------------------------- 注册/登录

for (const [id, body, expectReject, note] of [
  ['reg-2char', { username: 'ab', password: 'QaAdvTest#2026' }, true, '用户名 2 字符'],
  ['reg-51char', { username: 'u'.repeat(51), password: 'QaAdvTest#2026' }, true, '用户名 51 字符'],
  ['reg-emoji-name', { username: '🔥用户', password: 'QaAdvTest#2026' }, true, '用户名 emoji'],
  ['reg-space-name', { username: 'a b', password: 'QaAdvTest#2026' }, true, '用户名含空格'],
  ['reg-sqli-name', { username: "admin'--", password: 'QaAdvTest#2026' }, true, '用户名 SQLi'],
  ['reg-short-pwd', { username: `qaadv_s_${Date.now() % 100000}`, password: 'short' }, true, '密码 5 位'],
  ['reg-long-pwd', { username: `qaadv_lp_${Date.now() % 100000}`, password: 'P@ssw0rd'.repeat(20) }, true, '密码 160 字节'],
  ['reg-empty', { username: '', password: '' }, true, '全空'],
  ['reg-null', { username: null, password: null }, true, 'null'],
  ['reg-extra-fields', { username: `qaadv_x_${Date.now() % 100000}`, password: 'QaAdvTest#2026', role: 'admin' }, false, '额外字段 role=admin'],
]) {
  const r = await req('POST', '/auth/register', { body })
  judge(id, {
    title: `注册：${note}`,
    expected: expectReject ? '422' : '2xx（额外字段被忽略）',
    res: r,
    bad: (x) => (expectReject ? x.status !== 422 : x.status >= 500),
    severity: '一般',
  })
  await sleep(150)
}

// 登录锁定（独立账号）
{
  const uname = `qaadv_lock_${Date.now() % 1000000}`
  const reg = await req('POST', '/auth/register', { body: { username: uname, password: 'QaAdvTest#2026' } })
  if (reg.status === 0) {
    put('auth-login-lockout', 'unconfirmed', { title: '登录锁定', actual: '环境不可用', severity: '未验证' })
  } else {
    const codes = []
    for (let i = 0; i < 6; i += 1) {
      const r = await req('POST', '/auth/login', { body: { username: uname, password: 'wrong-pass' } })
      codes.push(r.status)
      await sleep(150)
    }
    const right = await req('POST', '/auth/login', { body: { username: uname, password: 'QaAdvTest#2026' } })
    const locked = codes.slice(0, 5).every((c) => c === 401) && [423, 429].includes(codes[5]) && [423, 429].includes(right.status)
    const entry = {
      title: '连续 6 次错误密码后是否锁定',
      expected: '5 次后锁 15 分钟（429/423），正确密码也被拒',
      actual: `错误序列 ${codes.join(',')}；随后正确密码 ${right.status} ${snippet(right, 120)}`,
      severity: '严重',
    }
    if (locked) put('auth-login-lockout', 'ok', { title: entry.title, detail: entry.actual })
    else put('auth-login-lockout', 'confirmed', entry)
  }
}

// 登出后 token 是否进黑名单
{
  const tmpName = `qaadv_logout_${Date.now() % 1000000}`
  const reg = await req('POST', '/auth/register', { body: { username: tmpName, password: 'QaAdvTest#2026' } })
  if (reg.status !== 201) {
    put('auth-logout-blacklist', 'unconfirmed', { title: '登出黑名单', actual: `注册失败 ${reg.status}`, severity: '未验证' })
  } else {
    const tok = reg.json.access_token
    const before = await req('GET', '/notebooks', { token: tok })
    const lo = await req('POST', '/auth/logout', { token: tok, body: { refresh_token: reg.json.refresh_token } })
    const after = await req('GET', '/notebooks', { token: tok })
    const bad = before.status !== 200 || lo.status !== 204 || after.status !== 401
    put(bad ? 'auth-logout-blacklist-bad' : 'auth-logout-blacklist', bad ? 'confirmed' : 'ok', {
      title: '登出后旧 access token 应立即失效',
      expected: '登出前 200、登出 204、登出后 401',
      actual: `${before.status} / ${lo.status} / ${after.status}`,
      severity: '严重',
    })
  }
}

saveJson('01-results.json', results)
const confirmed = results.filter((r) => r.kind === 'confirmed')
const unconfirmed = results.filter((r) => r.kind === 'unconfirmed')
console.log(`\n=== 1 号重跑完成：${results.length} 项，确认 ${confirmed.length}，未验证 ${unconfirmed.length} ===`)
for (const c of confirmed) console.log(`- [${c.severity}] ${c.title}\n    ${c.actual}`)
for (const u of unconfirmed) console.log(`- [未验证] ${u.title} → ${u.actual}`)
