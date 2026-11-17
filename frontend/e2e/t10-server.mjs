import { createServer } from 'node:http'
import { readFile } from 'node:fs/promises'
import { extname, join, normalize, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

/**
 * t10 浏览器验收用的假后端：静态托管构建产物 + 笔记本/文件/会话/流式对话接口。
 *
 * 只实现前端验收需要的那部分契约（ADR-001 第六节），状态放内存，重启即清。
 * 真流式（手动 write 每帧）才能验证「逐字渲染」与中途取消。
 */
const DIST = resolve(fileURLToPath(new URL('../../backend/frontend/dist/', import.meta.url)))
const PORT = Number(process.env.PORT || 4186)
const NOW = '2026-11-17T09:00:00Z'

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.woff': 'font/woff',
  '.woff2': 'font/woff2',
  '.ttf': 'font/ttf',
  '.svg': 'image/svg+xml',
}

const NOTEBOOK = {
  notebook_id: 'nb-1',
  title: '操作系统复习',
  created_at: '2026-11-10T08:00:00Z',
  updated_at: NOW,
  file_count: 2,
}

let files = [
  {
    file_id: 'f-1',
    title: 'os-ch3-进程与线程.docx',
    doc_type: 'docx',
    chunk_count: 8,
    added_at: '2026-11-10T08:10:00Z',
  },
  {
    file_id: 'f-2',
    title: 'os-ch4-死锁.pdf',
    doc_type: 'pdf',
    chunk_count: 12,
    added_at: '2026-11-11T08:10:00Z',
  },
]

const conversations = [
  {
    conversation_id: 'conv-1',
    title: '进程和线程的区别',
    created_at: '2026-11-16T08:00:00Z',
    last_message_at: '2026-11-16T08:05:00Z',
    message_count: 2,
  },
  {
    conversation_id: 'conv-2',
    title: '死锁的四个条件',
    created_at: '2026-11-15T08:00:00Z',
    last_message_at: '2026-11-15T08:05:00Z',
    message_count: 2,
  },
]

const messagesByConversation = {
  'conv-1': [
    {
      role: 'user',
      content: '进程和线程的区别是什么？',
      created_at: '2026-11-16T08:00:00Z',
      sources: null,
    },
    {
      role: 'assistant',
      content:
        '进程是资源分配的基本单位，线程是调度的基本单位。\n\n同一个进程内的线程共享地址空间。',
      created_at: '2026-11-16T08:01:00Z',
      sources: [
        {
          doc_title: 'os-ch3-进程与线程.docx',
          chunk_index: 1,
          score: 0.87,
          content: '进程拥有独立的地址空间；线程共享所属进程的地址空间与打开的文件。',
        },
      ],
    },
  ],
  'conv-2': [
    {
      role: 'user',
      content: '死锁的四个必要条件？',
      created_at: '2026-11-15T08:00:00Z',
      sources: null,
    },
    {
      role: 'assistant',
      content: '互斥、占有并等待、不可抢占、循环等待。',
      created_at: '2026-11-15T08:01:00Z',
      sources: [],
    },
  ],
}

const SOURCES = [
  {
    doc_title: 'os-ch3-进程与线程.docx',
    chunk_index: 1,
    score: 0.87,
    content:
      '进程拥有独立的地址空间；线程共享所属进程的地址空间与打开的文件。' +
      '线程切换不需要切换页表，因此开销比进程切换小得多。',
  },
]

const ANSWER =
  '进程和线程最核心的区别在「有没有独立地址空间」。\n\n' +
  '**进程**是资源分配单位，**线程**是调度单位；同进程内的线程共享地址空间。\n\n' +
  '所以线程切换更便宜，但一个线程崩溃可能拖垮整个进程。'

const sleep = (ms) => new Promise((done) => setTimeout(done, ms))
const frame = (event) => `data: ${JSON.stringify(event)}\n\n`

async function streamChat(req, res) {
  let raw = ''
  for await (const chunk of req) raw += chunk
  let body = {}
  try {
    body = JSON.parse(raw)
  } catch {
    body = {}
  }

  const conversationId = body.conversation_id || 'conv-new'
  res.writeHead(200, {
    'Content-Type': 'text/event-stream; charset=utf-8',
    'Cache-Control': 'no-cache',
    Connection: 'keep-alive',
    'X-Accel-Buffering': 'no',
  })
  res.flushHeaders?.()

  res.write(frame({ type: 'stage', stage: 'load_context', label: '加载偏好' }))
  await sleep(100)
  res.write(frame({ type: 'stage', stage: 'retrieve', label: '检索文档' }))
  await sleep(100)
  res.write(frame({ type: 'sources', sources: SOURCES }))
  await sleep(80)
  res.write(frame({ type: 'stage', stage: 'compose', label: '组织回答' }))

  let answer = ''
  for (const chunk of ANSWER.match(/[\s\S]{1,8}/g) ?? []) {
    await sleep(110)
    answer += chunk
    res.write(frame({ type: 'token', text: chunk }))
  }

  const history = messagesByConversation[conversationId] ?? []
  history.push({ role: 'user', content: body.message ?? '', created_at: NOW, sources: null })
  history.push({ role: 'assistant', content: answer, created_at: NOW, sources: SOURCES })
  messagesByConversation[conversationId] = history

  const existing = conversations.find((item) => item.conversation_id === conversationId)
  if (existing) {
    existing.message_count = history.length
    existing.last_message_at = NOW
  } else {
    conversations.unshift({
      conversation_id: conversationId,
      title: (body.message ?? '新对话').slice(0, 30),
      created_at: NOW,
      last_message_at: NOW,
      message_count: history.length,
    })
  }

  await sleep(120)
  res.write(
    frame({
      type: 'done',
      conversation_id: conversationId,
      knowledge_points: ['进程与线程', '地址空间'],
      selected_tools: ['web_search'],
    }),
  )
  res.end()
}

function sendJson(res, payload, status = 200) {
  res.writeHead(status, { 'Content-Type': MIME['.json'] })
  res.end(JSON.stringify(payload))
}

async function serveStatic(res, pathname) {
  const candidates = pathname === '/' ? ['index.html'] : [pathname, 'index.html']
  for (const candidate of candidates) {
    const path = normalize(join(DIST, candidate))
    if (!path.startsWith(DIST)) continue
    try {
      const file = await readFile(path)
      res.writeHead(200, { 'Content-Type': MIME[extname(path)] ?? 'application/octet-stream' })
      res.end(file)
      return
    } catch {
      /* 尝试下一个候选 */
    }
  }
  res.writeHead(404).end('not found')
}

createServer(async (req, res) => {
  const url = new URL(req.url ?? '/', `http://localhost:${PORT}`)
  const path = url.pathname
  const method = req.method ?? 'GET'

  if (method === 'POST' && path === '/api/notebooks/nb-1/chat/stream') {
    await streamChat(req, res)
    return
  }
  if (method === 'GET' && path === '/api/notebooks') {
    sendJson(res, { notebooks: [{ ...NOTEBOOK, file_count: files.length }] })
    return
  }
  if (method === 'GET' && path === '/api/notebooks/nb-1') {
    sendJson(res, {
      notebook_id: 'nb-1',
      title: '操作系统复习',
      created_at: NOTEBOOK.created_at,
      updated_at: NOW,
      file_count: files.length,
      files,
    })
    return
  }
  if (method === 'POST' && path === '/api/notebooks/nb-1/files') {
    // 不解析 multipart，只模拟「上传后文件出现在列表里」
    const file = {
      file_id: `f-upload-${files.length + 1}`,
      title: '新增课件-内存管理.pdf',
      doc_type: 'pdf',
      chunk_count: 5,
      added_at: NOW,
    }
    files = [...files, file]
    sendJson(res, {
      file_id: file.file_id,
      title: file.title,
      chunk_count: file.chunk_count,
      deduped: false,
    })
    return
  }
  if (method === 'DELETE' && path.startsWith('/api/notebooks/nb-1/files/')) {
    const fileId = path.split('/').pop()
    files = files.filter((file) => file.file_id !== fileId)
    res.writeHead(204).end()
    return
  }
  if (method === 'GET' && path === '/api/notebooks/nb-1/conversations') {
    sendJson(res, { conversations })
    return
  }
  if (method === 'GET' && path.endsWith('/messages')) {
    const conversationId = path.split('/')[5]
    sendJson(res, { messages: messagesByConversation[conversationId] ?? [] })
    return
  }
  if (path.startsWith('/api/')) {
    sendJson(res, {})
    return
  }
  await serveStatic(res, path)
}).listen(PORT, () => {
  console.log(`t10 server on http://localhost:${PORT} (dist: ${DIST})`)
})
