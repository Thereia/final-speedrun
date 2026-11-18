/**
 * 00 · 建档：两个账号 + 各自的笔记本 + 隔离/去重/对话用的真实文件。
 * 所有异常断言前先 GET /api/health。
 */
import fs from 'node:fs'
import path from 'node:path'
import {
  API,
  DATA_DIR,
  call,
  createNotebook,
  describe,
  getNotebook,
  guardHealth,
  health,
  loadJson,
  record,
  register,
  saveJson,
  snippet,
  stamp,
  uploadFile,
} from './review-tester2-lib.mjs'

const PASSWORD = 'Review2#2026'
const ts = stamp()
const userA = `qat2_a_${ts}`
const userB = `qat2_b_${ts}`

const h0 = await health()
if (h0.status !== 200) {
  record('env', 'setup-health', {
    title: '环境不可用，未验证：建档前 health 非 200',
    actual: `HTTP ${h0.status} ${h0.text ?? h0.error}`,
  })
  console.log('ABORT: backend health not 200')
  process.exit(2)
}

const a = await register(userA, PASSWORD)
const b = await register(userB, PASSWORD)
console.log('registered:', a.username, b.username)

async function mk(token, title) {
  const r = await createNotebook(token, title)
  if (r.status !== 200 && r.status !== 201) {
    await guardHealth(`setup-create-${title}`, describe(r))
    throw new Error(`create notebook failed: ${describe(r)}`)
  }
  return r.json.notebook_id
}

const nbAisolation = await mk(a.access_token, 'A-隔离测试')
const nbBisolation = await mk(b.access_token, 'B-隔离测试')
const nbA1 = await mk(a.access_token, 'A-去重甲')
const nbA2 = await mk(a.access_token, 'A-去重乙')
const nbChat = await mk(a.access_token, 'A-对话与时间')
const nbRender = await mk(a.access_token, 'A-输入渲染')
const nbUpload = await mk(a.access_token, 'A-上传边界')

const FIX = path.join('e2e', '_review-tester2-fixtures')
const fx = (name) => fs.readFileSync(path.join(FIX, name))

// A 的隔离笔记本放 alpha；B 的隔离笔记本放 valid.pdf
const upA1 = await uploadFile(a.access_token, nbAisolation, 'alpha.docx', fx('alpha.docx'))
const upB1 = await uploadFile(b.access_token, nbBisolation, 'valid.pdf', fx('valid.pdf'), 'application/pdf')
// 对话/渲染笔记本用同一份 alpha（第二次上传应 deduped）
const upChat = await uploadFile(a.access_token, nbChat, 'alpha.docx', fx('alpha.docx'))
const upRender = await uploadFile(a.access_token, nbRender, 'alpha.docx', fx('alpha.docx'))
// 去重：同一份 dedupe.docx 传到 A 的两个笔记本
const upD1 = await uploadFile(a.access_token, nbA1, 'dedupe.docx', fx('dedupe.docx'))

for (const [tag, r] of [
  ['up-A-isolation', upA1],
  ['up-B-isolation', upB1],
  ['up-chat', upChat],
  ['up-render', upRender],
  ['up-dedupe-first', upD1],
]) {
  if (r.status >= 500 || r.status === 0) {
    const h = await guardHealth(tag, describe(r))
    record(h.status === 200 ? 'confirmed' : 'env', tag, {
      title: `建档上传失败 ${tag}`,
      actual: describe(r),
      severity: '严重',
    })
  }
}

const state = {
  createdAt: new Date().toISOString(),
  password: PASSWORD,
  userA: { username: userA, access_token: a.access_token, refresh_token: a.refresh_token },
  userB: { username: userB, access_token: b.access_token, refresh_token: b.refresh_token },
  notebooks: {
    Aisolation: nbAisolation,
    Bisolation: nbBisolation,
    A1: nbA1,
    A2: nbA2,
    chat: nbChat,
    render: nbRender,
    upload: nbUpload,
  },
  files: {
    Aisolation: upA1.json,
    Bisolation: upB1.json,
    chat: upChat.json,
    render: upRender.json,
    dedupeA1: upD1.json,
  },
}
saveJson('state.json', state)

// 记录上传结果（不把成功当问题）
record('ok', 'setup', {
  title: '两个账号与 7 个笔记本创建成功，测试文件已上传',
  actual: `A=${userA} B=${userB}；alpha 二次上传 deduped=${upChat.json?.deduped} / 三次 deduped=${upRender.json?.deduped}`,
  evidence: state.files,
})

// 确认文件列表与切片数（去重响应本身不落盘解析时 chunk_count 来自已有文件）
const detail = await getNotebook(a.access_token, nbChat)
record('ok', 'setup-chat-notebook-detail', {
  title: '对话笔记本文件列表',
  actual: JSON.stringify(detail.json?.files ?? detail.text),
})
console.log('SETUP_STATE', JSON.stringify(state, null, 2))
