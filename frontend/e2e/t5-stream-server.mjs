import { createServer } from 'node:http'
import { readFile } from 'node:fs/promises'
import { extname, join, normalize, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

/**
 * t5 浏览器验证用的最小服务器：静态托管构建产物 + 真·分块 SSE。
 *
 * vite preview 只能整体返回响应，验证不了「token 一到就渲染」；
 * 这里用 Node http 手动 write 每一帧，Playwright 才能在中途截图。
 * 不依赖后端、不连 LLM，仅用于前端验收。
 */
const DIST = resolve(fileURLToPath(new URL('../../backend/frontend/dist/', import.meta.url)))
const PORT = Number(process.env.PORT || 4185)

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

const DOCS = {
  documents: [
    {
      document_id: 'd1',
      title: '线性代数课件.pdf',
      category: '课件',
      doc_type: 'pdf',
      chunk_count: 12,
      created_at: null,
    },
  ],
  total: 1,
}

const SOURCES = [
  {
    doc_title: '线性代数课件.pdf',
    chunk_index: 2,
    score: 0.8231,
    content:
      '矩阵的秩等于其行阶梯形中非零行的数量，也等于线性无关的列向量的最大个数。' +
      '求秩的常用做法是对矩阵做初等行变换，化到行阶梯形后数非零行；' +
      '也可以看最高阶非零子式的阶数。秩刻画了矩阵携带的信息量，决定了线性方程组解的自由度。',
  },
  {
    doc_title: '期末复习提纲.docx',
    chunk_index: 0,
    score: 0.71,
    content: '秩的几何意义：列空间维数。',
  },
]

const ANSWER =
  '矩阵的秩可以理解为这个矩阵里「真正独立的信息」有几行。\n\n' +
  '**直观说法**：把矩阵做初等行变换化成行阶梯形，非零行的条数就是秩。\n\n' +
  '**为什么重要**：秩决定了线性方程组有没有解、有多少自由变量。'

function frame(event) {
  return `data: ${JSON.stringify(event)}\n\n`
}

const sleep = (ms) => new Promise((done) => setTimeout(done, ms))

/** 按真实契约逐帧推送：stage → sources → token* → done */
async function streamChat(req, res) {
  let body = ''
  for await (const chunk of req) body += chunk
  const message = (() => {
    try {
      return JSON.parse(body).message ?? ''
    } catch {
      return ''
    }
  })()

  res.writeHead(200, {
    'Content-Type': 'text/event-stream; charset=utf-8',
    'Cache-Control': 'no-cache',
    Connection: 'keep-alive',
    'X-Accel-Buffering': 'no',
  })
  res.flushHeaders?.()

  const failMode = message.includes('错误')
  const breakMode = message.includes('中断')

  res.write(frame({ type: 'stage', stage: 'load_context', label: '加载偏好' }))
  await sleep(120)
  res.write(frame({ type: 'stage', stage: 'retrieve', label: '检索文档' }))
  await sleep(120)
  res.write(frame({ type: 'sources', sources: SOURCES }))
  await sleep(120)
  res.write(frame({ type: 'stage', stage: 'compose', label: '组织回答' }))

  const chunks = ANSWER.match(/[\s\S]{1,8}/g) ?? []
  const limit = breakMode ? 4 : failMode ? 5 : chunks.length
  for (let index = 0; index < limit; index += 1) {
    await sleep(140)
    res.write(frame({ type: 'token', text: chunks[index] }))
  }

  if (breakMode) {
    // 模拟连接被中途掐断：不发 done，直接断 socket
    await sleep(100)
    res.destroy()
    return
  }

  if (failMode) {
    await sleep(150)
    res.write(frame({ type: 'error', message: '对话失败: 模型服务超时' }))
    res.end()
    return
  }

  await sleep(150)
  res.write(
    frame({
      type: 'done',
      session_id: 'sess-from-stream',
      knowledge_points: ['矩阵的秩', '行阶梯形'],
      selected_tools: ['web_search'],
    }),
  )
  res.end()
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

  if (req.method === 'POST' && url.pathname === '/api/chat/stream') {
    await streamChat(req, res)
    return
  }
  if (req.method === 'GET' && url.pathname === '/api/documents/list') {
    res.writeHead(200, { 'Content-Type': MIME['.json'] })
    res.end(JSON.stringify(DOCS))
    return
  }
  if (url.pathname.startsWith('/api/')) {
    res.writeHead(200, { 'Content-Type': MIME['.json'] })
    res.end('{}')
    return
  }
  await serveStatic(res, url.pathname)
}).listen(PORT, () => {
  console.log(`t5 server on http://localhost:${PORT} (dist: ${DIST})`)
})
