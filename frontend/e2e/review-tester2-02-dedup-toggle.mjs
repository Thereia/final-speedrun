/**
 * 02 · 内容寻址去重（重点 B）+ 文件启停开关（重点 C）。
 * 用 SSE 的 sources 帧判断检索范围：收到 sources 立即断开，不等 30~60s 生成。
 */
import fs from 'node:fs'
import path from 'node:path'
import {
  call,
  describe,
  getNotebook,
  guardHealth,
  health,
  loadJson,
  readStream,
  record,
  uploadFile,
} from './review-tester2-lib.mjs'

const state = loadJson('state.json')
const A = state.userA.access_token
const nbA1 = state.notebooks.A1
const nbA2 = state.notebooks.A2
const nbRender = state.notebooks.render
const fileRender = state.files.render.file_id
const fx = fs.readFileSync(path.join('e2e', '_review-tester2-fixtures', 'dedupe.docx'))

const h = await health()
if (h.status !== 200) {
  record('env', 'dedup-health', {
    title: '环境不可用，未验证：去重测试前 health 非 200',
    actual: `HTTP ${h.status} ${h.text ?? h.error}`,
  })
  process.exit(2)
}

async function sourcesOf(nb, query) {
  const r = await readStream(A, nb, { message: query, learning_path: 'C' }, {
    maxMs: 30000,
    abortOnSources: true,
  })
  if (r.status === 0 || r.status >= 500) {
    await guardHealth(`dedup-stream-${nb}`, describe(r))
  }
  return r
}

function titles(sources) {
  return (sources ?? []).map((s) => s.doc_title)
}

/* ------------------------------------------------ B. 同一内容传到两个笔记本 */
const up2 = await uploadFile(A, nbA2, 'dedupe.docx', fx)
record(up2.status === 200 && up2.json?.deduped === true ? 'ok' : 'confirmed', 'dedup-second-upload', {
  title: '同一份文件第二次传到同账号的另一个笔记本',
  expected: '200 且 deduped=true，复用已有内容',
  actual: describe(up2),
  severity: up2.json?.deduped === true ? 'N/A' : '严重',
  evidence: { file_id: up2.json?.file_id, chunk_count: up2.json?.chunk_count, deduped: up2.json?.deduped },
})

const d1 = await getNotebook(A, nbA1)
const d2 = await getNotebook(A, nbA2)
const f1 = (d1.json?.files ?? []).find((f) => f.title === 'dedupe.docx')
const f2 = (d2.json?.files ?? []).find((f) => f.title === 'dedupe.docx')
const sameFileId = Boolean(f1 && f2 && f1.file_id === f2.file_id)
record(sameFileId && f1?.is_enabled !== false && f2?.is_enabled !== false ? 'ok' : 'confirmed', 'dedup-both-notebooks', {
  title: '去重后两个笔记本都能列出这份文件',
  expected: '两边各有一条关系、file_id 相同、默认勾选',
  actual: `A1=${JSON.stringify(f1)} A2=${JSON.stringify(f2)}`,
  severity: sameFileId ? 'N/A' : '一般',
})

const sA1 = await sourcesOf(nbA1, 'T2MARK-DEDUPE-20261118 这个标记是什么？')
const sA2 = await sourcesOf(nbA2, 'T2MARK-DEDUPE-20261118 这个标记是什么？')
const hitA1 = titles(sA1.sources).includes('dedupe.docx')
const hitA2 = titles(sA2.sources).includes('dedupe.docx')
record(hitA1 && hitA2 ? 'ok' : 'confirmed', 'dedup-retrieval-both', {
  title: '去重后两个笔记本都能检索到同一份内容',
  expected: '两个 notebook 的 sources 都包含 dedupe.docx',
  actual: `A1=[${titles(sA1.sources).join(',')}] A2=[${titles(sA2.sources).join(',')}]`,
  severity: hitA1 && hitA2 ? 'N/A' : '严重',
  evidence: { a1: sA1.sources, a2: sA2.sources },
})

/* ------------------------------------------------ B. 从其中一个笔记本删掉 */
const del = await call('DELETE', `/notebooks/${nbA1}/files/${f1?.file_id}`, { token: A })
if (del.status === 0 || del.status >= 500) await guardHealth('dedup-delete-one', describe(del))
record(del.status === 204 ? 'ok' : 'confirmed', 'dedup-delete-one', {
  title: '从 A1 删除去重文件的引用',
  expected: '204',
  actual: describe(del),
  severity: del.status === 204 ? 'N/A' : '严重',
})

const d1After = await getNotebook(A, nbA1)
const d2After = await getNotebook(A, nbA2)
const goneA1 = !(d1After.json?.files ?? []).some((f) => f.file_id === f1?.file_id)
const stillA2 = (d2After.json?.files ?? []).some((f) => f.file_id === f1?.file_id)
record(goneA1 && stillA2 ? 'ok' : 'confirmed', 'dedup-delete-scope', {
  title: '删除一个引用后另一个笔记本仍保留该文件',
  expected: 'A1 列表不再有、A2 列表仍有',
  actual: `A1 files=${JSON.stringify(d1After.json?.files)} A2 files=${JSON.stringify(d2After.json?.files)}`,
  severity: goneA1 && stillA2 ? 'N/A' : '严重',
})

const sA2After = await sourcesOf(nbA2, 'T2MARK-DEDUPE-20261118 这个标记是什么？')
const hitA2After = titles(sA2After.sources).includes('dedupe.docx')
record(hitA2After ? 'ok' : 'confirmed', 'dedup-delete-keeps-chunks', {
  title: '从 A1 删除后，A2 仍能检索到该文件内容',
  expected: 'A2 sources 仍包含 dedupe.docx',
  actual: `A2=[${titles(sA2After.sources).join(',')}] status=${sA2After.status}`,
  severity: hitA2After ? 'N/A' : '阻断',
  evidence: { sources: sA2After.sources },
})

const sA1After = await sourcesOf(nbA1, 'T2MARK-DEDUPE-20261118 这个标记是什么？')
record(!titles(sA1After.sources).includes('dedupe.docx') ? 'ok' : 'confirmed', 'dedup-delete-source-gone', {
  title: '从 A1 删除后，A1 检索不到该文件',
  expected: 'A1 sources 不含 dedupe.docx',
  actual: `A1=[${titles(sA1After.sources).join(',')}] status=${sA1After.status}`,
  severity: 'N/A',
})

/* 再传回 A1：仍应复用（A2 还引用着），并恢复检索 */
const upBack = await uploadFile(A, nbA1, 'dedupe.docx', fx)
const reA1 = await sourcesOf(nbA1, 'T2MARK-DEDUPE-20261118 这个标记是什么？')
record(
  upBack.status === 200 && upBack.json?.deduped === true && titles(reA1.sources).includes('dedupe.docx')
    ? 'ok'
    : 'confirmed',
  'dedup-reattach',
  {
    title: '删掉引用后重新上传到 A1（内容仍被 A2 引用）',
    expected: 'deduped=true 且 A1 恢复可检索',
    actual: `${describe(upBack)}; A1=[${titles(reA1.sources).join(',')}]`,
    severity: '一般',
  },
)

/* ------------------------------------------------ C. 文件启停开关 */
const before = await getNotebook(A, nbRender)
const beforeFile = (before.json?.files ?? []).find((f) => f.file_id === fileRender)
record(beforeFile?.is_enabled === true ? 'ok' : 'confirmed', 'toggle-default-on', {
  title: '文件默认勾选（is_enabled=true）',
  expected: 'true',
  actual: JSON.stringify(beforeFile),
  severity: 'N/A',
})

const sOn = await sourcesOf(nbRender, 'T2MARK-ALPHA-20261118 这个标记是什么？')
const onHit = titles(sOn.sources).includes('alpha.docx')
record(onHit ? 'ok' : 'confirmed', 'toggle-on-retrieval', {
  title: '勾选状态下能检索到 alpha.docx',
  expected: 'sources 含 alpha.docx',
  actual: `[${titles(sOn.sources).join(',')}] status=${sOn.status}`,
  severity: onHit ? 'N/A' : '严重',
})

const off = await call('PATCH', `/notebooks/${nbRender}/files/${fileRender}`, {
  token: A,
  body: { enabled: false },
})
if (off.status === 0 || off.status >= 500) await guardHealth('toggle-off', describe(off))
const afterOff = await getNotebook(A, nbRender)
const offFile = (afterOff.json?.files ?? []).find((f) => f.file_id === fileRender)
record(
  off.status === 204 && offFile?.is_enabled === false ? 'ok' : 'confirmed',
  'toggle-off-not-delete',
  {
    title: '取消勾选后文件仍在列表里，只是 is_enabled=false',
    expected: '204；列表仍有该文件且 is_enabled=false',
    actual: `PATCH=${off.status}; file=${JSON.stringify(offFile)}`,
    severity: off.status === 204 && offFile ? 'N/A' : '严重',
  },
)

const sOff = await sourcesOf(nbRender, 'T2MARK-ALPHA-20261118 这个标记是什么？')
const offHit = titles(sOff.sources).includes('alpha.docx')
record(!offHit ? 'ok' : 'confirmed', 'toggle-off-retrieval', {
  title: '取消勾选后检索不再命中该文件',
  expected: 'sources 不含 alpha.docx（本笔记本只有这一个文件时应为空）',
  actual: `[${titles(sOff.sources).join(',')}] count=${sOff.sources?.length ?? 'null'} status=${sOff.status}`,
  severity: !offHit ? 'N/A' : '阻断',
  evidence: { sources: sOff.sources },
})

const on = await call('PATCH', `/notebooks/${nbRender}/files/${fileRender}`, {
  token: A,
  body: { enabled: true },
})
const sRe = await sourcesOf(nbRender, 'T2MARK-ALPHA-20261118 这个标记是什么？')
const reHit = titles(sRe.sources).includes('alpha.docx')
record(on.status === 204 && reHit ? 'ok' : 'confirmed', 'toggle-reenable', {
  title: '重新勾选后检索恢复',
  expected: '204 且 sources 重新含 alpha.docx',
  actual: `PATCH=${on.status}; [${titles(sRe.sources).join(',')}]`,
  severity: on.status === 204 && reHit ? 'N/A' : '严重',
})

console.log('DONE dedup + toggle')
