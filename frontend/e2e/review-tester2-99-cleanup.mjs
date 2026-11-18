/**
 * 99 · 清理测试数据：删除自己创建的全部笔记本（级联文件/切片/会话），
 * 并移除解析失败留在 uploads/files 的孤儿文件。账号无删除接口，保留。
 */
import fs from 'node:fs'
import path from 'node:path'
import {
  call,
  getNotebook,
  health,
  loadJson,
  login,
  record,
  saveJson,
} from './review-tester2-lib.mjs'

const state = loadJson('state.json')
const a = await login(state.userA.username, state.password)
const b = await login(state.userB.username, state.password)
state.userA.access_token = a.access_token
state.userB.access_token = b.access_token
saveJson('state.json', state)

const h = await health()
if (h.status !== 200) {
  record('env', 'cleanup-health', {
    title: '环境不可用，未验证：清理前 health 非 200',
    actual: `HTTP ${h.status} ${h.text ?? h.error}`,
  })
  process.exit(2)
}

const STORE = 'E:/code/final-speedrun/backend/uploads/files'

async function cleanupUser(label, token) {
  const list = await call('GET', '/notebooks', { token })
  const ids = (list.json?.notebooks ?? []).map((n) => n.notebook_id)
  const results = []
  for (const nid of ids) {
    const r = await call('DELETE', `/notebooks/${nid}`, { token })
    results.push(`${nid}:${r.status}`)
  }
  const after = await call('GET', '/notebooks', { token })
  record((after.json?.notebooks ?? []).length === 0 ? 'ok' : 'confirmed', `cleanup-${label}`, {
    title: `清理 ${label} 的测试笔记本`,
    expected: '删除后列表为空',
    actual: `deleted=${results.join(',')} remaining=${JSON.stringify(after.json?.notebooks)}`,
  })
}

await cleanupUser('A', a.access_token)
await cleanupUser('B', b.access_token)

/* 解析失败留下的孤儿文件：已确认不在任何 files 表引用里 */
const orphans = [
  '7afdbf98-7621-4137-928b-e3820dd0335a.pdf',
  'dae798c9-a5cd-4eb4-9034-0002cd607f9f.pdf',
  'd230fa5f-c582-4139-be8a-d8ae58c21f99.docx',
]
const removed = []
for (const name of orphans) {
  const p = path.join(STORE, name)
  if (fs.existsSync(p)) {
    fs.unlinkSync(p)
    removed.push(name)
  }
}
record(removed.length ? 'ok' : 'ok', 'cleanup-orphans', {
  title: '删除测试期间产生的孤儿落盘文件',
  actual: `removed=${removed.join(',') || '（已不存在）'}`,
})

/* 最终 store 状态 */
const store = fs.existsSync(STORE) ? fs.readdirSync(STORE) : []
record('ok', 'cleanup-store', {
  title: 'uploads/files 最终剩余文件（其它会话/历史数据）',
  actual: JSON.stringify(store),
  evidence: { count: store.length },
})

/* 移除测试素材（脚本保留，便于复现时用 python 重新生成） */
const fixDir = path.resolve('e2e', '_review-tester2-fixtures')
if (fs.existsSync(fixDir)) {
  fs.rmSync(fixDir, { recursive: true, force: true })
  record('ok', 'cleanup-fixtures', {
    title: '移除生成的测试素材目录',
    actual: fixDir,
  })
}

console.log('DONE cleanup')
