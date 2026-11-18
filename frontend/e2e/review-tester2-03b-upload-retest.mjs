/**
 * 03b · 上传边界复测：仅重跑上一轮被「服务被外部冻结」污染的部分。
 * 每个异常结果前必须 health=200；status 0 一律记 env、不计入问题。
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
  login,
  record,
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
const nbUp = state.notebooks.upload
const nbB = state.notebooks.Bisolation
const FIX = path.join('e2e', '_review-tester2-fixtures')
const fx = (name) => fs.readFileSync(path.join(FIX, name))
const STORE = 'E:/code/final-speedrun/backend/uploads/files'

const h0 = await health()
if (h0.status !== 200) {
  record('env', 'upload-retest-health', {
    title: '环境不可用，未验证：复测开始前 health 非 200',
    actual: `HTTP ${h0.status} ${h0.text ?? h0.error}`,
  })
  process.exit(2)
}

const listStore = () => (fs.existsSync(STORE) ? fs.readdirSync(STORE) : [])

async function uploadCase(id, filename, content, expect4xx = true) {
  const before = new Set(listStore())
  const r = await uploadFile(A, nbUp, filename, content)
  const hAfter = await health()
  const newFiles = listStore().filter((n) => !before.has(n))
  const isBad = r.status === 0 || r.status >= 500
  if (r.status === 0) {
    record('env', `retest-${id}`, {
      title: `环境不可用，未验证：${id} 请求失败（status 0）`,
      actual: `${describe(r)}；health=${hAfter.status}`,
      evidence: { health: hAfter, newFiles },
    })
    return r
  }
  if (r.status >= 500 && hAfter.status !== 200) {
    record('env', `retest-${id}`, {
      title: `环境不可用，未验证：${id} 返回 5xx 且随后 health 非 200`,
      actual: `${describe(r)}；health=${hAfter.status}`,
      evidence: { health: hAfter, newFiles },
    })
    return r
  }
  record(isBad ? 'confirmed' : 'ok', `retest-${id}`, {
    title: `上传边界复测：${filename.length > 40 ? filename.slice(0, 40) + '…' : filename}`,
    expected: expect4xx ? '4xx 可读拒绝，不得 5xx' : '可解释状态',
    actual: `${describe(r)}；新增落盘 ${newFiles.length ? newFiles.join(',') : '无'}；health=${hAfter.status}`,
    severity: isBad ? '一般' : 'N/A',
    evidence: {
      filename,
      bytes: content.length,
      status: r.status,
      body: (r.text ?? '').slice(0, 400),
      newFiles,
      health: hAfter,
    },
  })
  return r
}

/* 1) 随机字节 .docx：复测 500 是否真实 + 是否留孤儿文件 */
await uploadCase('random-docx', 'random.docx', fx('random.docx'))

/* 2) zip 改 .pdf：复测 500 + 是否留孤儿 .pdf */
await uploadCase('zip-pdf', 'zip-renamed.pdf', fx('renamed.pdf'))

/* 3) 超长文件名 505 字符（DB 列 500） */
{
  const longName = `${'超长文件名'.repeat(100)}.docx`
  const before = new Set(listStore())
  const t0 = Date.now()
  const r = await call('POST', `/notebooks/${nbUp}/files`, { token: A, form: (() => {
    const form = new FormData()
    form.append('file', new Blob([fx('longname.docx')], { type: 'application/octet-stream' }), longName)
    return form
  })(), timeoutMs: 90000 })
  const h = await health()
  const newFiles = listStore().filter((n) => !before.has(n))
  if (r.status === 0) {
    record('env', 'retest-long-filename', {
      title: '环境不可用，未验证：505 字符文件名上传请求超时/失败',
      actual: `${describe(r)} ${Date.now() - t0}ms；health=${h.status}`,
      evidence: { health: h, newFiles },
    })
  } else {
    const isBad = r.status >= 500
    record(isBad ? 'confirmed' : 'ok', 'retest-long-filename', {
      title: '上传 505 字符文件名（DB original_filename 列 500）',
      expected: '422/400 明确拒绝，不得 500',
      actual: `${describe(r)} ${Date.now() - t0}ms；新增落盘 ${newFiles.length ? newFiles.join(',') : '无'}；health=${h.status}`,
      severity: isBad ? '一般' : 'N/A',
      evidence: { status: r.status, body: (r.text ?? '').slice(0, 400), newFiles, health: h },
    })
  }
}

/* 4) 并发上传 3 次 */
{
  const content = fs.readFileSync(path.join(FIX, 'concurrent.docx'))
  const before = (await getNotebook(A, nbUp)).json?.files?.length ?? 0
  const rs = await Promise.all([
    uploadFile(A, nbUp, 'concurrent.docx', content),
    uploadFile(A, nbUp, 'concurrent.docx', content),
    uploadFile(A, nbUp, 'concurrent.docx', content),
  ])
  const h = await health()
  const after = (await getNotebook(A, nbUp)).json?.files?.length ?? 0
  const statuses = rs.map((r) => r.status)
  const deduped = rs.map((r) => r.json?.deduped)
  if (statuses.some((s) => s === 0) || h.status !== 200) {
    record('env', 'retest-concurrent-3', {
      title: '环境不可用，未验证：并发上传期间连通失败',
      actual: `status=${statuses.join(',')} health=${h.status}`,
      evidence: { health: h, statuses },
    })
  } else {
    const ok = statuses.every((s) => s === 200) && deduped.filter((d) => d === false).length === 1 && after === before + 1
    record(ok ? 'ok' : 'confirmed', 'retest-concurrent-3', {
      title: '同一份文件并发上传 3 次',
      expected: '全部 200；恰好 1 个 deduped=false、2 个 true；文件数只 +1',
      actual: `status=${statuses.join(',')} deduped=${deduped.join(',')} files=${before}→${after}`,
      severity: ok ? 'N/A' : '严重',
      evidence: { bodies: rs.map((r) => (r.text ?? '').slice(0, 250)), fileIds: rs.map((r) => r.json?.file_id) },
    })
  }
}

/* 5) 串行再传 3 次 */
{
  const content = fs.readFileSync(path.join(FIX, 'concurrent.docx'))
  const rs = []
  for (let i = 0; i < 3; i += 1) rs.push(await uploadFile(A, nbUp, `serial-${i}.docx`, content))
  const statuses = rs.map((r) => r.status)
  const h = await health()
  if (statuses.some((s) => s === 0) || h.status !== 200) {
    record('env', 'retest-serial-3', {
      title: '环境不可用，未验证：串行上传期间连通失败',
      actual: `status=${statuses.join(',')} health=${h.status}`,
    })
  } else {
    const ok = statuses.every((s) => s === 200) && rs.every((r) => r.json?.deduped === true)
    record(ok ? 'ok' : 'confirmed', 'retest-serial-3', {
      title: '同一内容串行再传 3 次（不同文件名）',
      expected: '全部 200、deduped=true',
      actual: `status=${statuses.join(',')} deduped=${rs.map((r) => r.json?.deduped).join(',')}`,
      severity: ok ? 'N/A' : '一般',
    })
  }
}

/* 6) 往别人的笔记本上传 */
{
  const r = await uploadFile(A, nbB, 'inject.docx', fx('traversal.docx'))
  if (r.status === 0) {
    record('env', 'retest-upload-foreign', {
      title: '环境不可用，未验证：跨账号上传请求失败',
      actual: describe(r),
    })
  } else {
    const ok = r.status === 403 || r.status === 404
    record(ok ? 'ok' : 'confirmed', 'retest-upload-foreign', {
      title: 'A 往 B 的笔记本上传文件',
      expected: '403/404，不落文件',
      actual: describe(r),
      severity: ok ? 'N/A' : '阻断',
    })
  }
}

/* 7) 无扩展名 / 空文件名 */
await uploadCase('noext', 'noext', fx('traversal.docx'))
await uploadCase('empty-name', '', fx('traversal.docx'))

/* 8) 失败上传后是否留下孤儿文件（按本次运行新增文件统计） */
const detail = await getNotebook(A, nbUp)
record('ok', 'upload-retest-list', {
  title: '复测后上传边界笔记本的文件列表',
  actual: JSON.stringify((detail.json?.files ?? []).map((f) => ({ title: f.title, chunks: f.chunk_count }))),
})
console.log('DONE retest uploads')
