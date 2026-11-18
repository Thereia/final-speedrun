/**
 * 09 · 收尾核对：
 * - C 的跨笔记本开关独立性（同一 file_id，A1 停用不影响 A2）
 * - H 失败上传的孤儿文件是否被任何笔记本引用
 * - J 的 token 类型混用
 * - D/E 的服务端数据证据（stages、时区标记）
 * - 5 万字符复现一次
 */
import fs from 'node:fs'
import path from 'node:path'
import {
  call,
  describe,
  getNotebook,
  health,
  loadJson,
  login,
  record,
  readStream,
  saveJson,
  uploadFile,
} from './review-tester2-lib.mjs'

const state = loadJson('state.json')
const a = await login(state.userA.username, state.password)
const b = await login(state.userB.username, state.password)
state.userA.access_token = a.access_token
state.userB.access_token = b.access_token
saveJson('state.json', state)
const A = a.access_token
const B = b.access_token

const h0 = await health()
if (h0.status !== 200) {
  record('env', 'final-health', {
    title: '环境不可用，未验证：收尾核对前 health 非 200',
    actual: `HTTP ${h0.status} ${h0.text ?? h0.error}`,
  })
  process.exit(2)
}

/* 1) 跨笔记本开关独立性 */
const nbA1 = state.notebooks.A1
const nbA2 = state.notebooks.A2
const detail1 = await getNotebook(A, nbA1)
const detail2 = await getNotebook(A, nbA2)
const f1 = (detail1.json?.files ?? []).find((f) => f.title === 'dedupe.docx')
const f2 = (detail2.json?.files ?? []).find((f) => f.title === 'dedupe.docx')
if (f1 && f2) {
  const off = await call('PATCH', `/notebooks/${nbA1}/files/${f1.file_id}`, { token: A, body: { enabled: false } })
  const s1 = await readStream(A, nbA1, { message: 'T2MARK-DEDUPE-20261118', learning_path: 'C' }, { maxMs: 30000, abortOnSources: true })
  const s2 = await readStream(A, nbA2, { message: 'T2MARK-DEDUPE-20261118', learning_path: 'C' }, { maxMs: 30000, abortOnSources: true })
  const t1 = (s1.sources ?? []).map((x) => x.doc_title)
  const t2 = (s2.sources ?? []).map((x) => x.doc_title)
  const ok = off.status === 204 && !t1.includes('dedupe.docx') && t2.includes('dedupe.docx')
  record(ok ? 'ok' : 'confirmed', 'C-cross-notebook-toggle', {
    title: '同一 file_id 在 A1 停用，不影响 A2 的检索',
    expected: 'A1 sources 不含 dedupe.docx；A2 仍含',
    actual: `PATCH=${off.status}; A1=[${t1.join(',')}] A2=[${t2.join(',')}]`,
    severity: ok ? 'N/A' : '阻断',
  })
  await call('PATCH', `/notebooks/${nbA1}/files/${f1.file_id}`, { token: A, body: { enabled: true } })
} else {
  record('unconfirmed', 'C-cross-notebook-toggle', {
    title: '跨笔记本开关测试的前置文件缺失',
    actual: `A1=${JSON.stringify(detail1.json?.files)} A2=${JSON.stringify(detail2.json?.files)}`,
  })
}

/* 2) 孤儿文件：解析失败 500 后落盘的文件是否被任何笔记本引用 */
const allNotebooks = await call('GET', '/notebooks', { token: A })
const ids = (allNotebooks.json?.notebooks ?? []).map((n) => n.notebook_id)
const referenced = new Set()
for (const nid of ids) {
  const d = await getNotebook(A, nid)
  for (const f of d.json?.files ?? []) referenced.add(f.file_id)
}
const STORE = 'E:/code/final-speedrun/backend/uploads/files'
const storeFiles = fs.existsSync(STORE) ? fs.readdirSync(STORE) : []
const orphanCandidates = ['dae798c9-a5cd-4eb4-9034-0002cd607f9f.pdf', '7afdbf98-7621-4137-928b-e3820dd0335a.pdf']
const orphanEvidence = orphanCandidates.map((name) => ({
  name,
  exists: storeFiles.includes(name),
  referenced: referenced.has(name.replace(/\.pdf$/, '')),
  size: fs.existsSync(path.join(STORE, name)) ? fs.statSync(path.join(STORE, name)).size : null,
}))
const realOrphans = orphanEvidence.filter((o) => o.exists && !o.referenced)
record(realOrphans.length ? 'confirmed' : 'ok', 'H-orphan-files', {
  title: '解析失败的上传在磁盘留下未被任何笔记本引用的孤儿文件',
  expected: '解析失败应删除已落盘文件；uploads/files 里不应有未被 files 表引用的文件',
  actual: `孤儿：${JSON.stringify(realOrphans)}；A 的笔记本文件引用数=${referenced.size}`,
  severity: realOrphans.length ? '一般' : 'N/A',
  evidence: { orphanEvidence, storeFilesSample: storeFiles.slice(-12) },
})

/* 3) token 类型混用 */
const rtAsAccess = await call('GET', '/notebooks', { token: state.userA.refresh_token })
record(rtAsAccess.status === 401 ? 'ok' : 'confirmed', 'J-refresh-as-access', {
  title: '把 refresh_token 当 Bearer access_token 使用',
  expected: '401（Wrong token type）',
  actual: describe(rtAsAccess),
  severity: rtAsAccess.status === 401 ? 'N/A' : '严重',
})
const atAsRefresh = await call('POST', '/auth/refresh', { body: { refresh_token: A } })
record(atAsRefresh.status === 401 ? 'ok' : 'confirmed', 'J-access-as-refresh', {
  title: '把 access_token 传给 /auth/refresh',
  expected: '401（Wrong token type）',
  actual: describe(atAsRefresh),
  severity: atAsRefresh.status === 401 ? 'N/A' : '严重',
})

/* 4) A 的笔记本列表不包含 B 的笔记本 */
const aList = await call('GET', '/notebooks', { token: A })
const aIds = (aList.json?.notebooks ?? []).map((n) => n.notebook_id)
const leaked = aIds.includes(state.notebooks.Bisolation)
record(!leaked ? 'ok' : 'confirmed', 'A-list-isolation', {
  title: 'A 的笔记本列表不包含 B 的笔记本',
  expected: '列表里没有 B 的 notebook_id',
  actual: `A notebooks=${aIds.length} leaked=${leaked}`,
  severity: leaked ? '阻断' : 'N/A',
})

/* 5) D/E 的服务端数据：stages 与带时区的时间 */
const convs = await call('GET', `/notebooks/${state.notebooks.chat}/conversations`, { token: A })
const target = (convs.json?.conversations ?? []).find((c) => (c.title ?? '').startsWith('T2MARK'))
let messagesEvidence = null
if (target) {
  const msgs = await call('GET', `/notebooks/${state.notebooks.chat}/conversations/${target.conversation_id}/messages`, {
    token: A,
  })
  const assistant = (msgs.json?.messages ?? []).find((m) => m.role === 'assistant')
  messagesEvidence = {
    created_at: assistant?.created_at,
    stages: assistant?.stages,
    assistantKeys: Object.keys(assistant ?? {}),
    hasSelectedToolsField: Object.prototype.hasOwnProperty.call(assistant ?? {}, 'selected_tools'),
    sourcesCount: assistant?.sources?.length ?? 0,
  }
}
record(
  target && messagesEvidence?.stages?.length && /([+-]\d{2}:\d{2}|Z)$/.test(messagesEvidence.created_at ?? '')
    ? 'ok'
    : 'confirmed',
  'D-server-evidence',
  {
    title: '历史消息接口：stages 已落库、created_at 带时区',
    expected: 'stages 非空且含数字；created_at 以 +00:00 结尾',
    actual: JSON.stringify(messagesEvidence),
    severity: 'N/A',
    evidence: { conversation: target, messages: messagesEvidence },
  },
)
record(messagesEvidence && messagesEvidence.hasSelectedToolsField === false ? 'confirmed' : 'ok', 'D-history-tools-missing', {
  title: '历史消息不返回 selected_tools，导致「本轮流程」摘要刷新后少了「· N 个工具」',
  expected: '同一条消息刷新前后摘要一致',
  actual: `历史 assistant 字段=${messagesEvidence ? Object.keys(messagesEvidence).join(',') : '无'}；新建时流程框=「6 个阶段 · 2 个工具」，刷新后=「6 个阶段」`,
  severity: '轻微',
})

/* 6) 5 万字符复现 */
{
  const huge = '测'.repeat(50000)
  const hBefore = await health()
  const r = await readStream(A, state.notebooks.render, { message: huge, learning_path: 'C' }, { maxMs: 60000 })
  const hAfter = await health()
  if (r.status === 0 || hBefore.status !== 200 || hAfter.status !== 200) {
    record('env', 'I-50k-repro', {
      title: '环境不可用，未验证：5 万字符复现时连通失败',
      actual: `status=${r.status} health=${hBefore.status}/${hAfter.status}`,
    })
  } else {
    record(r.errorFrame ? 'confirmed' : 'ok', 'I-50k-repro', {
      title: '5 万字符提问复现（第二次）',
      expected: '不应把上游 400 原文直接当对话错误',
      actual: `status=${r.status} frames=${JSON.stringify(r.frameNames)} error=${JSON.stringify(r.errorFrame)}`,
      severity: r.errorFrame ? '一般' : 'N/A',
      evidence: { ms: r.ms, firstByteMs: r.firstByteMs },
    })
  }
}

/* 7) 顺带记录 notebook 时间的时区形态（当前只显示日期，未构成可复现的 8h 偏差） */
const nd = await getNotebook(A, state.notebooks.chat)
record('ok', 'E-notebook-time-shape', {
  title: '笔记本 created_at/updated_at 的序列化形态',
  actual: JSON.stringify({ created_at: nd.json?.created_at, updated_at: nd.json?.updated_at }),
})

console.log('DONE final checks')
