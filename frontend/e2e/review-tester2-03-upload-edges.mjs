/**
 * 03 · 文件上传边界（重点 H）。
 * 0 字节 / 随机字节 .docx / zip 改名 .pdf / ../ 文件名 / 超长文件名 / 连传 3 次（并发与串行）。
 * 只读文件系统核对落盘位置，不写数据库、不改产品代码。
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
  record,
  uploadFile,
} from './review-tester2-lib.mjs'

const state = loadJson('state.json')
const A = state.userA.access_token
const nbUp = state.notebooks.upload
const nbB = state.notebooks.Bisolation
const FIX = path.join('e2e', '_review-tester2-fixtures')
const fx = (name) => fs.readFileSync(path.join(FIX, name))
const STORE = 'E:/code/final-speedrun/backend/uploads/files'

const h = await health()
if (h.status !== 200) {
  record('env', 'upload-health', {
    title: '环境不可用，未验证：上传边界测试前 health 非 200',
    actual: `HTTP ${h.status} ${h.text ?? h.error}`,
  })
  process.exit(2)
}

const listStore = () => (fs.existsSync(STORE) ? fs.readdirSync(STORE) : [])
const beforeStore = new Set(listStore())

async function caseUpload(id, filename, content, { expect4xx = false, note = '' } = {}) {
  const before = Date.now()
  const r = await uploadFile(A, nbUp, filename, content)
  const after = Date.now()
  const isBad = r.status === 0 || r.status >= 500
  if (isBad) await guardHealth(`upload-${id}`, describe(r))
  const healthOk = (await health()).status === 200
  const newly = listStore().filter((n) => !beforeStore.has(n))
  newly.forEach((n) => beforeStore.add(n))
  const orphanCandidates = newly.filter((n) => {
    const p = path.join(STORE, n)
    try {
      const st = fs.statSync(p)
      return st.mtimeMs >= before - 1000 && st.mtimeMs <= after + 2000 && n !== `${r.json?.file_id}` + path.extname(n)
    } catch {
      return false
    }
  })
  const kind = isBad ? (healthOk ? 'confirmed' : 'env') : 'ok'
  record(kind, `upload-${id}`, {
    title: `上传边界：${note || filename}`,
    expected: expect4xx ? '4xx 可读拒绝，不得 5xx' : '不破坏服务；状态可解释',
    actual: `${describe(r)}${orphanCandidates.length ? `；期间新增未知落盘文件 ${orphanCandidates.join(',')}` : ''}`,
    severity: isBad ? '一般' : 'N/A',
    evidence: {
      filename,
      bytes: content.length,
      status: r.status,
      body: (r.text ?? '').slice(0, 400),
      newStoreFiles: newly,
      healthAfter: healthOk,
    },
  })
  return r
}

/* 1) 0 字节 */
await caseUpload('empty-docx', 'empty.docx', fx('empty.docx'), { expect4xx: true, note: '0 字节 .docx' })
await caseUpload('empty-pdf', 'empty.pdf', fx('empty.pdf'), { expect4xx: true, note: '0 字节 .pdf' })

/* 2) 随机字节改名 .docx */
await caseUpload('random-bytes-docx', 'random.docx', fx('random.docx'), {
  expect4xx: true,
  note: '随机 10KB 字节改名 .docx',
})

/* 3) 真 zip 改名 .pdf */
await caseUpload('zip-renamed-pdf', 'zip-renamed.pdf', fx('renamed.pdf'), {
  expect4xx: true,
  note: 'zip 压缩包改名 .pdf',
})

/* 4) 路径穿越文件名（内容唯一，确保真的走落盘/解析） */
const traversal = await caseUpload('traversal-filename', '../../etc/passwd.docx', fx('traversal.docx'), {
  note: '文件名 ../../etc/passwd.docx',
})
const escaped = [
  'E:/code/final-speedrun/backend/uploads/etc/passwd.docx',
  'E:/code/final-speedrun/etc/passwd.docx',
  'E:/etc/passwd.docx',
  'C:/Windows/evil.docx',
].filter((p) => fs.existsSync(p))
record(escaped.length === 0 ? 'ok' : 'confirmed', 'upload-traversal-written', {
  title: '路径穿越文件名没有写到 uploads 目录之外',
  expected: '只保留 basename，实际落盘为 uploads/files/<uuid>.docx',
  actual: escaped.length ? `发现越界文件：${escaped.join(', ')}` : '无越界文件',
  severity: escaped.length ? '阻断' : 'N/A',
  evidence: {
    returnedTitle: traversal.json?.title,
    fileId: traversal.json?.file_id,
    escaped,
    storeFiles: listStore(),
  },
})

/* 4b) 反斜杠穿越 + 只有文件名 */
await caseUpload('backslash-filename', '..\\..\\evil.docx', fx('traversal.docx'), {
  note: 'Windows 反斜杠文件名 ..\\..\\evil.docx（内容与上同一份，预期去重）',
})

/* 5) 超长文件名（600 字符） */
const longName = `${'超长文件名'.repeat(100)}.docx` // 500 个汉字 + .docx
record('ok', 'upload-longname-length', {
  title: '构造的超长文件名长度',
  actual: `${longName.length} 字符（${Buffer.byteLength(longName)} 字节）`,
})
const longRes = await caseUpload('long-filename', longName, fx('longname.docx'), {
  expect4xx: true,
  note: `文件名 ${longName.length} 字符（DB 列 500）`,
})

/* 6) 连传 3 次：并发 */
{
  const content = fx('concurrent.docx')
  const before = (await getNotebook(A, nbUp)).json?.files?.length ?? 0
  const rs = await Promise.all([
    uploadFile(A, nbUp, 'concurrent.docx', content),
    uploadFile(A, nbUp, 'concurrent.docx', content),
    uploadFile(A, nbUp, 'concurrent.docx', content),
  ])
  const afterDetail = await getNotebook(A, nbUp)
  const after = afterDetail.json?.files?.length ?? 0
  const statuses = rs.map((r) => r.status)
  const deduped = rs.map((r) => r.json?.deduped)
  if (statuses.some((s) => s === 0 || s >= 500)) await guardHealth('upload-concurrent-3', statuses.join(','))
  const ok = statuses.every((s) => s === 200) && deduped.filter((d) => d === false).length === 1 && after === before + 1
  record(ok ? 'ok' : 'confirmed', 'upload-concurrent-3', {
    title: '同一份文件并发上传 3 次',
    expected: '全部 200；恰好 1 个 deduped=false、2 个 true；文件数只 +1',
    actual: `status=${statuses.join(',')} deduped=${deduped.join(',')} files=${before}→${after}`,
    severity: ok ? 'N/A' : '严重',
    evidence: {
      bodies: rs.map((r) => (r.text ?? '').slice(0, 250)),
      health: await health(),
      fileIds: rs.map((r) => r.json?.file_id),
    },
  })
}

/* 7) 连传 3 次：串行 */
{
  const content = fx('concurrent.docx')
  const rs = []
  for (let i = 0; i < 3; i += 1) {
    rs.push(await uploadFile(A, nbUp, `serial-${i}.docx`, content))
  }
  const statuses = rs.map((r) => r.status)
  if (statuses.some((s) => s === 0 || s >= 500)) await guardHealth('upload-serial-3', statuses.join(','))
  const ok = statuses.every((s) => s === 200) && rs.every((r) => r.json?.deduped === true)
  record(ok ? 'ok' : 'confirmed', 'upload-serial-3', {
    title: '同一内容串行再传 3 次（不同文件名）',
    expected: '全部 200、deduped=true，不重复入库',
    actual: `status=${statuses.join(',')} deduped=${rs.map((r) => r.json?.deduped).join(',')}`,
    severity: ok ? 'N/A' : '一般',
  })
}

/* 8) 往别人的笔记本上传 */
{
  const r = await uploadFile(A, nbB, 'inject.docx', fx('traversal.docx'))
  if (r.status === 0 || r.status >= 500) await guardHealth('upload-foreign-notebook', describe(r))
  record(r.status === 403 || r.status === 404 ? 'ok' : 'confirmed', 'upload-foreign-notebook', {
    title: 'A 往 B 的笔记本上传文件',
    expected: '403/404，不落文件',
    actual: describe(r),
    severity: r.status === 403 || r.status === 404 ? 'N/A' : '阻断',
  })
}

/* 9) 完全不带扩展名 / 空文件名 */
await caseUpload('no-extension', 'noext', fx('traversal.docx'), { expect4xx: true, note: '无扩展名' })
await caseUpload('empty-filename', '', fx('traversal.docx'), { expect4xx: true, note: '空文件名' })

/* 收尾：列出最终文件列表（用于报告核对条目数） */
const finalDetail = await getNotebook(A, nbUp)
record('ok', 'upload-final-list', {
  title: '上传边界笔记本最终文件列表',
  actual: JSON.stringify(
    (finalDetail.json?.files ?? []).map((f) => ({ title: f.title, chunks: f.chunk_count, id: f.file_id })),
  ),
  evidence: { longFilenameStatus: longRes.status, fileCount: finalDetail.json?.files?.length },
})
console.log('DONE uploads')
