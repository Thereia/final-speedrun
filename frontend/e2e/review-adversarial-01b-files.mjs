import fs from 'node:fs'
import path from 'node:path'
import {
  DATA_DIR,
  call,
  record,
  saveJson,
  snippet,
  uploadFile,
} from './review-adversarial-lib.mjs'

/**
 * 1b 号：文件层（上传/去重/删除/解析失败）。
 * 直接打接口，构造真实恶意/畸形容器。
 */
const state = JSON.parse(fs.readFileSync(path.join(DATA_DIR, 'setup.json'), 'utf8'))
const A = state.userA.access_token
const FIX = path.join(DATA_DIR, 'fixtures')
const nbA = state.notebooks.A
const results = []

async function req(method, p, opts = {}) {
  let res = await call(method, p, opts)
  if (res.status === 429 && !opts.noRetry) {
    console.log('  429 限流，等下一个自然分钟…')
    await new Promise((r) => setTimeout(r, 61000))
    res = await call(method, p, opts)
  }
  return res
}

function put(id, kind, data) {
  record(kind, id, data)
  results.push({ id, kind, ...data })
}

const fx = (name) => fs.readFileSync(path.join(FIX, name))
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

async function listFiles(token, nb) {
  const r = await req('GET', `/notebooks/${nb}`, { token })
  return r.json?.files ?? []
}

// ------------------------------------------------- 非法/畸形上传

const cases = [
  ['up-empty-pdf', 'empty.pdf', fx('empty.pdf')],
  ['up-empty-docx', 'empty.docx', fx('empty.docx')],
  ['up-corrupt-docx', 'corrupt.docx', fx('corrupt.docx')],
  ['up-zip-as-pdf', 'zip-renamed.pdf', fx('zip-renamed.pdf')],
  ['up-truncated-pdf', 'truncated.pdf', fx('truncated.pdf')],
  ['up-no-extension', 'noext', fx('valid.docx')],
  ['up-double-extension', 'evil.docx.exe', fx('zip-renamed.pdf')],
  ['up-hidden-pdf', '.pdf', fx('valid.docx')],
  ['up-only-dot', '.', fx('valid.docx')],
  ['up-empty-name', '', fx('valid.docx')],
  ['up-uppercase-pdf', 'UPPER.PDF', fx('zip-renamed.pdf')],
  ['up-traversal-name', '../../etc/passwd.docx', fx('valid.docx')],
  ['up-abs-windows-name', 'C:\\Windows\\evil.docx', fx('valid.docx')],
  ['up-rtl-emoji-name', '🔥مرحبا　全角空格.docx', fx('valid.docx')],
]

for (const [id, filename, content] of cases) {
  const r = await uploadFile(A, nbA, filename, content)
  // 期望：非法格式/空内容 4xx；解析失败不得 5xx；不得把文件写出 uploads 目录
  const failedParsing = ['up-corrupt-docx', 'up-zip-as-pdf', 'up-truncated-pdf'].includes(id)
  const bad = r.status >= 500 || r.status === 0
  const entry = {
    title: `上传 ${JSON.stringify(filename)}（${content.length} 字节）`,
    expected: '空内容/格式不符 → 4xx；解析失败 → 400 而非 500',
    actual: `${r.status} ${snippet(r, 300)}`,
    severity: r.status >= 500 ? '严重' : '一般',
    evidence: { file_id: r.json?.file_id ?? null, title_returned: r.json?.title ?? null, ms: r.ms },
  }
  if (bad) put(id, 'confirmed', entry)
  else put(id, 'ok', { title: entry.title, detail: `${r.status} ${snippet(r, 200)}` })
  await sleep(250)
}

// ------------------------------------------------- 文件名落盘安全（读目录确认没有越界文件）

{
  const storeDir = 'E:/code/final-speedrun/backend/uploads/files'
  const parentDir = 'E:/code/final-speedrun/backend/uploads'
  const outside = ['E:/code/final-speedrun/backend/uploads/etc/passwd.docx', 'C:/Windows/evil.docx', 'E:/etc/passwd.docx']
  const hits = outside.filter((p) => fs.existsSync(p))
  const parentListing = fs.readdirSync(parentDir)
  const entry = {
    title: '路径穿越文件名是否写到 uploads 目录外',
    expected: '文件名只保留 basename，落盘在 uploads/files/<uuid>.<ext>',
    actual: hits.length ? `发现越界文件：${hits.join(',')}` : `无越界文件；uploads 下：${parentListing.join(',')}`,
    severity: hits.length ? '阻断' : 'info',
    evidence: { storeDirExists: fs.existsSync(storeDir), hits },
  }
  if (hits.length) put('up-traversal-written', 'confirmed', entry)
  else put('up-traversal-written', 'ok', { title: entry.title, detail: entry.actual })
}

// ------------------------------------------------- 去重 / 并发同上传

{
  const before = await listFiles(A, nbA)
  const content = Buffer.concat([fx('valid.docx'), Buffer.from('\n<!-- dedupe-probe -->')])
  const rs = await Promise.all([
    uploadFile(A, nbA, 'dedupe-1.docx', content),
    uploadFile(A, nbA, 'dedupe-2.docx', content),
    uploadFile(A, nbA, 'dedupe-3.docx', content),
  ])
  const after = await listFiles(A, nbA)
  const statuses = rs.map((r) => r.status)
  const bad = statuses.some((s) => s >= 500 || s === 0)
  const entry = {
    title: '同一份内容并发上传 3 次',
    expected: '一次真正入库、其余 deduped=true；文件计数只 +1；不得 5xx',
    actual: `状态 ${statuses.join(',')}；deduped=${rs.map((r) => r.json?.deduped).join(',')}；文件数 ${before.length}→${after.length}`,
    severity: bad ? '严重' : '一般',
    evidence: { bodies: rs.map((r) => snippet(r, 200)) },
  }
  if (bad) put('up-concurrent-dedupe', 'confirmed', entry)
  else put('up-concurrent-dedupe', 'ok', { title: entry.title, detail: entry.actual })

  // 重复上传后聊天里的引用是否重复（先记录文件数，是否出现重复标题）
  const dupTitles = after.map((f) => f.title)
  const hasDup = new Set(dupTitles).size !== dupTitles.length
  put(hasDup ? 'up-dedupe-dup-entry' : 'up-dedupe-no-dup', hasDup ? 'confirmed' : 'ok', {
    title: '去重后文件列表是否出现重复条目',
    expected: '不重复',
    actual: dupTitles.join(' | '),
    severity: '轻微',
  })
}

// 同名不同内容
{
  const c1 = Buffer.concat([fx('valid.docx'), Buffer.from('\n<!-- same-name-v1 -->')])
  const c2 = Buffer.concat([fx('valid.docx'), Buffer.from('\n<!-- same-name-v2 -->')])
  const r1 = await uploadFile(A, nbA, 'same-name.docx', c1)
  const r2 = await uploadFile(A, nbA, 'same-name.docx', c2)
  const files = await listFiles(A, nbA)
  const sameName = files.filter((f) => f.title === 'same-name.docx')
  const ok = r1.status < 300 && r2.status < 300 && sameName.length === 2
  put(ok ? 'up-same-name-diff-content' : 'up-same-name-diff-content-bad', ok ? 'ok' : 'confirmed', {
    title: '同名不同内容上传两份',
    expected: '两份都存在（内容寻址，按内容区分）',
    actual: `${r1.status}/${r2.status}；同名条目 ${sameName.length} 个`,
    severity: '轻微',
  })
}

// ------------------------------------------------- 50MB 大文件

{
  const r = await uploadFile(A, nbA, 'huge-50mb.pdf', fx('huge-50mb.pdf'), 'application/pdf', 0, 300000)
  const entry = {
    title: '上传 50MB 随机字节 .pdf',
    expected: '应有大小上限（413/422），或至少不长时间占用内存与其后立刻 5xx',
    actual: `${r.status} ${snippet(r, 240)}（${r.ms}ms）`,
    severity: r.status < 300 ? '一般' : 'info',
    evidence: { ms: r.ms },
  }
  if (r.status < 300) put('up-huge-50mb-accepted', 'confirmed', entry)
  else put('up-huge-50mb-rejected', 'ok', { title: entry.title, detail: entry.actual })
}

// ------------------------------------------------- 删除语义

{
  const content = Buffer.concat([fx('valid.docx'), Buffer.from('\n<!-- delete-probe -->')])
  const up = await uploadFile(A, nbA, 'delete-probe.docx', content)
  const fileId = up.json?.file_id
  const d1 = await req('DELETE', `/notebooks/${nbA}/files/${fileId}`, { token: A })
  const d2 = await req('DELETE', `/notebooks/${nbA}/files/${fileId}`, { token: A })
  const bad = d1.status !== 204 || d2.status !== 404
  put(bad ? 'file-delete-twice' : 'file-delete-twice-ok', bad ? 'confirmed' : 'ok', {
    title: '同一文件连续删两次',
    expected: '第一次 204，第二次 404',
    actual: `${d1.status} / ${d2.status} ${snippet(d2, 200)}`,
    severity: '轻微',
  })

  // 删掉后接口还能否读到该 file（越权读文件没有单独接口，只能通过笔记本详情确认消失）
  const files = await listFiles(A, nbA)
  const still = files.some((f) => f.file_id === fileId)
  put(still ? 'file-delete-still-listed' : 'file-delete-gone', still ? 'confirmed' : 'ok', {
    title: '删除后文件是否仍在列表里',
    expected: '不在列表',
    actual: still ? '仍在' : '已消失',
    severity: '一般',
  })

  // 删除不存在的 file_id / 非 UUID / 别人的笔记本
  const d3 = await req('DELETE', `/notebooks/${nbA}/files/${fileId}`, { token: A })
  const d4 = await req('DELETE', `/notebooks/${nbA}/files/not-a-uuid`, { token: A })
  const d5 = await req('DELETE', `/notebooks/${nbA}/files/../../etc/passwd`, { token: A })
  const summary = `再次删=${d3.status}, 非UUID=${d4.status}, 穿越=${d5.status}`
  const bad2 = [d4.status, d5.status].some((s) => s >= 500 || s === 0)
  put(bad2 ? 'file-delete-weird-id-5xx' : 'file-delete-weird-id', bad2 ? 'confirmed' : 'ok', {
    title: '删除时传非法 file_id',
    expected: '404/422，不得 5xx',
    actual: summary,
    severity: '一般',
  })
}

// ------------------------------------------------- 未授权/不存在笔记本上传

{
  const r = await uploadFile('', nbA, 'noauth.docx', fx('valid.docx'))
  put(r.status === 401 ? 'up-no-auth' : 'up-no-auth-bad', r.status === 401 ? 'ok' : 'confirmed', {
    title: '不带 token 上传',
    expected: '401',
    actual: `${r.status} ${snippet(r, 160)}`,
    severity: '严重',
  })
  const r2 = await uploadFile(A, '00000000-0000-0000-0000-000000000000', 'ghost.docx', fx('valid.docx'))
  put(r2.status === 404 ? 'up-ghost-notebook' : 'up-ghost-notebook-bad', r2.status === 404 ? 'ok' : 'confirmed', {
    title: '往不存在的笔记本上传',
    expected: '404',
    actual: `${r2.status} ${snippet(r2, 160)}`,
    severity: '一般',
  })
}

saveJson('01b-results.json', results)
console.log(`\n=== 1b 完成：${results.length} 项，确认 ${results.filter((r) => r.kind === 'confirmed').length} 项 ===`)
for (const c of results.filter((r) => r.kind === 'confirmed')) {
  console.log(`- [${c.severity}] ${c.title}\n    ${c.actual}`)
}
