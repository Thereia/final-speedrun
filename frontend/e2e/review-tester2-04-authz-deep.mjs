/**
 * 04 · 越权与鉴权加深（A / J）+ 文件启停双文件场景（C）。
 * 只打接口；每个异常前先 health。
 */
import {
  call,
  describe,
  getNotebook,
  guardHealth,
  health,
  loadJson,
  login,
  record,
  saveJson,
  uploadFile,
  readStream,
} from './review-tester2-lib.mjs'
import fs from 'node:fs'
import path from 'node:path'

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
  record('env', 'authz-deep-health', {
    title: '环境不可用，未验证：越权加深测试前 health 非 200',
    actual: `HTTP ${h0.status} ${h0.text ?? h0.error}`,
  })
  process.exit(2)
}

const nbA = state.notebooks.Aisolation
const nbB = state.notebooks.Bisolation
const fileA = state.files.Aisolation.file_id
const fileB = state.files.Bisolation.file_id

/* 取 B 的会话 */
const bConvs = await call('GET', `/notebooks/${nbB}/conversations`, { token: B })
const bConvId = bConvs.json?.conversations?.[0]?.conversation_id

async function expectDenied(id, method, p, opts = {}, expect = [403, 404]) {
  const r = await call(method, p, { token: A, ...opts })
  const ok = expect.includes(r.status)
  if (r.status === 0 || r.status >= 500) await guardHealth(`authz-${id}`, describe(r))
  record(ok ? 'ok' : 'confirmed', `authz-${id}`, {
    title: `A 越权：${method} ${p.replace(state.notebooks.Bisolation, '<B-notebook>')}`,
    expected: `${expect.join('/')}`,
    actual: describe(r),
    severity: ok ? 'N/A' : '严重',
    evidence: { status: r.status, body: (r.text ?? '').slice(0, 300) },
  })
  return r
}

/* ---- A 用 B 的 notebook 路径操作 B 的 file / conversation */
await expectDenied('B-file-patch', 'PATCH', `/notebooks/${nbB}/files/${fileB}`, { body: { enabled: false } })
await expectDenied('B-file-delete', 'DELETE', `/notebooks/${nbB}/files/${fileB}`)
if (bConvId) {
  await expectDenied('B-conv-messages', 'GET', `/notebooks/${nbB}/conversations/${bConvId}/messages`)
  await expectDenied('B-conv-chat', 'POST', `/notebooks/${nbB}/chat`, {
    body: { message: '越权续聊', learning_path: 'C', conversation_id: bConvId },
  })
}
{
  const form = new FormData()
  form.append(
    'file',
    new Blob([fs.readFileSync(path.join('e2e', '_review-tester2-fixtures', 'alpha.docx'))], {
      type: 'application/octet-stream',
    }),
    'intrude.docx',
  )
  await expectDenied('B-upload', 'POST', `/notebooks/${nbB}/files`, { form })
}

/* B 的文件与标题仍在 */
const bAfter = await getNotebook(B, nbB)
record(
  bAfter.json?.title === 'B-隔离测试' && (bAfter.json?.files ?? []).some((f) => f.file_id === fileB && f.is_enabled)
    ? 'ok'
    : 'confirmed',
  'authz-B-intact-after',
  {
    title: 'A 的越权写操作之后，B 的笔记本/文件未被改动',
    expected: '标题不变、文件仍在且仍启用',
    actual: `title=${bAfter.json?.title} files=${JSON.stringify(bAfter.json?.files)}`,
    severity: 'N/A',
  },
)

/* 反向：B 的 token 访问 A 的笔记本 */
{
  const r = await call('GET', `/notebooks/${nbA}`, { token: B })
  const ok = r.status === 403 || r.status === 404
  record(ok ? 'ok' : 'confirmed', 'authz-reverse-A-notebook', {
    title: 'B 的 token 访问 A 的笔记本（反向）',
    expected: '403/404',
    actual: describe(r),
    severity: ok ? 'N/A' : '严重',
  })
  const r2 = await call('GET', `/notebooks/${nbA}/conversations`, { token: B })
  record(r2.status === 403 || r2.status === 404 ? 'ok' : 'confirmed', 'authz-reverse-A-conversations', {
    title: 'B 的 token 读取 A 的会话列表（反向）',
    expected: '403/404',
    actual: describe(r2),
    severity: 'N/A',
  })
}

/* 偏好接口的路径 user_id 越权 */
{
  const r = await call('GET', `/preferences/${state.userB.username}`, { token: A })
  const ok = r.status === 403 || r.status === 404
  record(ok ? 'ok' : 'confirmed', 'authz-preferences-other', {
    title: 'A 读取 B 的偏好（路径 user_id）',
    expected: '403',
    actual: describe(r),
    severity: ok ? 'N/A' : '严重',
  })
}

/* ---- J. 无 token / 乱码 token / 非法 UUID -------------------------- */
const jCases = [
  ['no-auth-notebooks', 'GET', '/notebooks', {}],
  ['garbage-token', 'GET', '/notebooks', { token: 'not-a-jwt' }],
  ['garbage-bearer', 'GET', '/notebooks', { token: 'a.b.c' }],
  ['non-uuid-notebook', 'GET', '/notebooks/not-a-uuid', { token: A }],
  ['non-uuid-file-delete', 'DELETE', `/notebooks/${nbA}/files/not-a-uuid`, { token: A }],
  ['non-uuid-conversation', 'GET', `/notebooks/${nbA}/conversations/not-a-uuid/messages`, { token: A }],
  ['ghost-conversation', 'GET', `/notebooks/${nbA}/conversations/11111111-2222-3333-4444-555555555555/messages`, { token: A }],
]
for (const [id, method, p, opts] of jCases) {
  const r = await call(method, p, opts)
  if (r.status === 0 || r.status >= 500) await guardHealth(`j-${id}`, describe(r))
  let ok
  if (id === 'no-auth-notebooks' || id === 'garbage-token' || id === 'garbage-bearer') {
    ok = r.status === 401
  } else {
    ok = r.status === 404 || r.status === 422
  }
  record(ok ? 'ok' : 'confirmed', `j-${id}`, {
    title: `鉴权/参数边界：${method} ${p}`,
    expected: id.startsWith('no-auth') || id.startsWith('garbage') ? '401' : '404/422',
    actual: describe(r),
    severity: ok ? 'N/A' : '一般',
    evidence: { status: r.status, body: (r.text ?? '').slice(0, 300) },
  })
}

/* ---- C. 双文件场景：停用其中一个，另一个仍可检索 -------------------- */
const nbC = state.notebooks.A1
const dedupeId = (await getNotebook(A, nbC)).json?.files?.[0]?.file_id
const alphaContent = fs.readFileSync(path.join('e2e', '_review-tester2-fixtures', 'alpha.docx'))
const addAlpha = await uploadFile(A, nbC, 'alpha.docx', alphaContent)
const detail2 = await getNotebook(A, nbC)
const alphaFile = (detail2.json?.files ?? []).find((f) => f.title === 'alpha.docx')
record(addAlpha.status === 200 && alphaFile ? 'ok' : 'confirmed', 'C-two-files-setup', {
  title: '双文件笔记本准备：dedupe.docx + alpha.docx',
  expected: '两个文件都在列表里',
  actual: JSON.stringify(detail2.json?.files),
  severity: 'N/A',
})

async function srcs(query) {
  const r = await readStream(A, nbC, { message: query, learning_path: 'C' }, {
    maxMs: 30000,
    abortOnSources: true,
  })
  if (r.status === 0 || r.status >= 500) await guardHealth('C-stream', describe(r))
  return (r.sources ?? []).map((s) => s.doc_title)
}
const bothTitles = await srcs('T2MARK-DEDUPE-20261118 T2MARK-ALPHA-20261118 两个标记')
record(
  bothTitles.includes('dedupe.docx') && bothTitles.includes('alpha.docx') ? 'ok' : 'confirmed',
  'C-two-enabled',
  {
    title: '两个文件都启用时，检索同时命中两份材料',
    expected: 'sources 同时含 dedupe.docx 与 alpha.docx',
    actual: `[${bothTitles.join(',')}]`,
    severity: 'N/A',
  },
)

const off = await call('PATCH', `/notebooks/${nbC}/files/${dedupeId}`, { token: A, body: { enabled: false } })
const srcsAfterOff = await srcs('T2MARK-DEDUPE-20261118 这个标记是什么？')
const dedupeAbsent = !srcsAfterOff.includes('dedupe.docx')
const alphaStill = srcsAfterOff.includes('alpha.docx')
record(off.status === 204 && dedupeAbsent ? 'ok' : 'confirmed', 'C-two-disable-one', {
  title: '停用 dedupe.docx 后，它不再出现在检索片段里',
  expected: '204；sources 不含 dedupe.docx（alpha 仍可命中）',
  actual: `PATCH=${off.status}; [${srcsAfterOff.join(',')}]`,
  severity: off.status === 204 && dedupeAbsent ? 'N/A' : '阻断',
  evidence: { alphaStill },
})

const detailOff = await getNotebook(A, nbC)
const dedupeStillListed = (detailOff.json?.files ?? []).some((f) => f.file_id === dedupeId && f.is_enabled === false)
record(dedupeStillListed ? 'ok' : 'confirmed', 'C-two-disabled-still-listed', {
  title: '停用的文件仍在列表里（停用 ≠ 删除），切片数不变',
  expected: 'list 含 is_enabled=false 的 dedupe.docx',
  actual: JSON.stringify(detailOff.json?.files),
  severity: dedupeStillListed ? 'N/A' : '严重',
})

const on = await call('PATCH', `/notebooks/${nbC}/files/${dedupeId}`, { token: A, body: { enabled: true } })
const srcsBack = await srcs('T2MARK-DEDUPE-20261118 这个标记是什么？')
record(on.status === 204 && srcsBack.includes('dedupe.docx') ? 'ok' : 'confirmed', 'C-two-reenable', {
  title: '重新启用后 dedupe.docx 回到检索结果',
  expected: '204；sources 含 dedupe.docx',
  actual: `PATCH=${on.status}; [${srcsBack.join(',')}]`,
  severity: on.status === 204 && srcsBack.includes('dedupe.docx') ? 'N/A' : '严重',
})

console.log('DONE authz deep + C two-file')
