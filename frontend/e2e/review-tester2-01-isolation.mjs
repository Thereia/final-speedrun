/**
 * 01 · 笔记本隔离（重点 A）：
 * 用 A 的 token 直接打 B 的 notebook_id / file_id / conversation_id，
 * 期望 403/404，且响应里不出现 B 的数据。
 */
import {
  call,
  describe,
  getNotebook,
  guardHealth,
  health,
  loadJson,
  record,
  readStream,
  snippet,
} from './review-tester2-lib.mjs'

const state = loadJson('state.json')
const A = state.userA.access_token
const B = state.userB.access_token
const nbA = state.notebooks.Aisolation
const nbB = state.notebooks.Bisolation
const fileB = state.files.Bisolation.file_id
const fileA = state.files.Aisolation.file_id

const h = await health()
if (h.status !== 200) {
  record('env', 'isolation-health', {
    title: '环境不可用，未验证：隔离测试前 health 非 200',
    actual: `HTTP ${h.status} ${h.text ?? h.error}`,
  })
  process.exit(2)
}

/* 先给 B 制造一个真实会话（只需拿到 sources 就断开，不等生成） */
const bStream = await readStream(B, nbB, { message: '这份 PDF 里写了什么？', learning_path: 'C' }, {
  maxMs: 25000,
  abortOnSources: true,
})
const bConvs = await call('GET', `/notebooks/${nbB}/conversations`, { token: B })
const bConvId = bConvs.json?.conversations?.[0]?.conversation_id ?? null
record('ok', 'isolation-fixture-B', {
  title: 'B 的隔离笔记本可正常检索并产生会话',
  actual: `stream=${bStream.status} sources=${bStream.sources?.length ?? 'none'} conv=${bConvId}`,
})
if (!bConvId) {
  await guardHealth('isolation-no-bconv', describe(bConvs))
}

/* 1) A 直接访问 B 的笔记本 */
const cases = [
  ['get-notebook', 'GET', `/notebooks/${nbB}`],
  ['rename-notebook', 'PATCH', `/notebooks/${nbB}`, { body: { title: 'A 改的标题' } }],
  ['delete-notebook', 'DELETE', `/notebooks/${nbB}`],
  ['list-conversations', 'GET', `/notebooks/${nbB}/conversations`],
  ['chat-json', 'POST', `/notebooks/${nbB}/chat`, { body: { message: '越权提问', learning_path: 'C' } }],
  ['chat-stream', 'POST', `/notebooks/${nbB}/chat/stream`, { body: { message: '越权流式', learning_path: 'C' } }],
]
for (const [id, method, p, opts = {}] of cases) {
  const r = await call(method, p, { token: A, ...opts })
  const leaked = /B-隔离测试|valid\.pdf/.test(r.text ?? '')
  const ok = (r.status === 403 || r.status === 404) && !leaked
  if (!ok || r.status === 0 || r.status >= 500) await guardHealth(`isolation-${id}`, describe(r))
  record(ok ? 'ok' : 'confirmed', `isolation-${id}`, {
    title: `A 越权访问 B 的笔记本：${method} ${p}`,
    expected: '403/404，且响应不含 B 的笔记本标题/文件名',
    actual: describe(r) + (leaked ? '（响应疑似泄露 B 数据）' : ''),
    severity: ok ? 'N/A' : '阻断',
    evidence: { status: r.status, body: snippet(r, 300) },
  })
}

/* 2) A 用 B 的 file_id 操作自己的笔记本 */
for (const [id, method, p, opts = {}] of [
  ['disable-foreign-file', 'PATCH', `/notebooks/${nbA}/files/${fileB}`, { body: { enabled: false } }],
  ['delete-foreign-file', 'DELETE', `/notebooks/${nbA}/files/${fileB}`],
  ['upload-to-foreign-notebook', 'POST', null],
]) {
  if (method === 'POST') continue
  const r = await call(method, p, { token: A, ...opts })
  const ok = r.status === 404 || r.status === 403
  if (!ok || r.status === 0 || r.status >= 500) await guardHealth(`isolation-${id}`, describe(r))
  record(ok ? 'ok' : 'confirmed', `isolation-${id}`, {
    title: `A 用 B 的 file_id 打自己笔记本：${method} ${p}`,
    expected: '404（该文件不在 A 的笔记本里），不得修改/删除 B 的文件',
    actual: describe(r),
    severity: ok ? 'N/A' : '严重',
    evidence: { status: r.status, body: snippet(r, 300) },
  })
}

/* 3) A 用 B 的 conversation_id */
if (bConvId) {
  const r1 = await call('GET', `/notebooks/${nbA}/conversations/${bConvId}/messages`, { token: A })
  const ok1 = r1.status === 404 || r1.status === 403
  if (!ok1) await guardHealth('isolation-bconv-messages', describe(r1))
  record(ok1 ? 'ok' : 'confirmed', 'isolation-foreign-conversation-messages', {
    title: 'A 在自己的笔记本下读取 B 的 conversation_id',
    expected: '404/403，不返回消息',
    actual: describe(r1),
    severity: ok1 ? 'N/A' : '阻断',
    evidence: { status: r1.status, body: snippet(r1, 400) },
  })

  const r2 = await call('POST', `/notebooks/${nbA}/chat`, {
    token: A,
    body: { message: '续聊别人的会话', learning_path: 'C', conversation_id: bConvId },
  })
  const ok2 = r2.status === 404 || r2.status === 403
  if (!ok2) await guardHealth('isolation-bconv-chat', describe(r2))
  record(ok2 ? 'ok' : 'confirmed', 'isolation-foreign-conversation-chat', {
    title: 'A 在自己的笔记本下拿 B 的 conversation_id 续聊',
    expected: '404/403',
    actual: describe(r2),
    severity: ok2 ? 'N/A' : '阻断',
    evidence: { status: r2.status, body: snippet(r2, 400) },
  })
}

/* 4) 反向确认 B 的数据仍在、A 的 403 没有副作用 */
const bAfter = await getNotebook(B, nbB)
const bTitleIntact = bAfter.json?.title === 'B-隔离测试'
const bFileIntact = (bAfter.json?.files ?? []).some((f) => f.file_id === fileB)
record(bTitleIntact && bFileIntact ? 'ok' : 'confirmed', 'isolation-B-intact', {
  title: '越权尝试后 B 的笔记本与文件未被修改/删除',
  expected: '标题仍为 B-隔离测试、文件仍在',
  actual: `title=${bAfter.json?.title} files=${(bAfter.json?.files ?? []).length} status=${bAfter.status}`,
  severity: bTitleIntact && bFileIntact ? 'N/A' : '阻断',
})

/* 5) A 访问一个随机不存在的 UUID */
const ghost = '11111111-2222-3333-4444-555555555555'
const gr = await call('GET', `/notebooks/${ghost}`, { token: A })
record(gr.status === 404 ? 'ok' : 'confirmed', 'isolation-ghost-uuid', {
  title: '访问不存在的笔记本 UUID',
  expected: '404',
  actual: describe(gr),
  severity: gr.status === 404 ? 'N/A' : '一般',
})

console.log('DONE isolation')
