// @vitest-environment jsdom
import { describe, expect, it } from 'vitest'
import {
  buildConversationMarkdown,
  conversationTitle,
  exportFileName,
  formatExportedAt,
} from '../lib/conversation-export'
import type { Message } from '../types'

const MESSAGES: Message[] = [
  {
    id: 'm1',
    role: 'user',
    content: '2PL 能避免死锁吗？',
    timestamp: '2026-11-18T09:00:00Z',
  },
  {
    id: 'm2',
    role: 'assistant',
    content: '不能。2PL 只保证冲突可串行化。',
    timestamp: '2026-11-18T09:00:42Z',
    // 这些都属于界面元信息，导出时不该出现
    knowledge_points: ['2PL 不能避免死锁'],
    selected_tools: ['knowledge_explainer'],
    sources: [
      { doc_title: '数据库系统原理.docx', chunk_index: 0, score: 0.5, content: '原文片段' },
    ],
    stages: ['检索文档', '组织回答'],
    streaming: false,
  },
]

describe('笔记本导出 markdown', () => {
  it('包含标题与每条消息的角色 / 时间 / 正文', () => {
    const markdown = buildConversationMarkdown('矩阵的秩', MESSAGES)

    expect(markdown).toContain('# 矩阵的秩')
    expect(markdown).toContain('## 用户 · 2026-11-18')
    expect(markdown).toContain('## 助手 · 2026-11-18')
    expect(markdown).toContain('2PL 能避免死锁吗？')
    expect(markdown).toContain('不能。2PL 只保证冲突可串行化。')
  })

  it('不把知识点 / 检索片段 / 工具 / HTML 混进导出内容', () => {
    const markdown = buildConversationMarkdown('矩阵的秩', MESSAGES)

    expect(markdown).not.toContain('知识点')
    expect(markdown).not.toContain('检索到的相关片段')
    expect(markdown).not.toContain('数据库系统原理.docx')
    expect(markdown).not.toContain('原文片段')
    expect(markdown).not.toContain('knowledge_explainer')
    expect(markdown).not.toContain('<p')
    expect(markdown).not.toContain('<div')
    expect(markdown).not.toContain('<span')
  })

  it('没有正文的占位消息不占一行', () => {
    const markdown = buildConversationMarkdown('空笔记本', [
      { id: 'm3', role: 'assistant', content: '   ', timestamp: '2026-11-18T09:00:00Z' },
    ])

    expect(markdown.trim()).toBe('# 空笔记本')
  })

  it('标题优先用笔记本标题，没有就用第一句提问', () => {
    expect(conversationTitle('期末复习', MESSAGES)).toBe('期末复习')
    expect(conversationTitle(null, MESSAGES)).toBe('2PL 能避免死锁吗？')
    expect(conversationTitle('   ', [])).toBe('未命名笔记本')
  })

  it('时间解析失败时不写 Invalid Date', () => {
    expect(formatExportedAt('not-a-date')).toBe('')
  })
})

describe('导出文件名', () => {
  it('是「笔记本标题-YYYYMMDD.md」', () => {
    expect(exportFileName('矩阵的秩', new Date(2026, 10, 18))).toBe('矩阵的秩-20261118.md')
  })

  it('标题里的路径分隔符等非法字符会被替换，过长会被截断', () => {
    expect(exportFileName('a/b:c*d', new Date(2026, 10, 18))).toBe('a_b_c_d-20261118.md')
    const long = exportFileName('长'.repeat(200), new Date(2026, 10, 18))
    expect(long.length).toBeLessThanOrEqual('长'.repeat(60).length + '-20261118.md'.length)
    expect(long.endsWith('-20261118.md')).toBe(true)
  })

  it('标题为空时用兜底名', () => {
    expect(exportFileName('   ', new Date(2026, 0, 2))).toBe('未命名笔记本-20260102.md')
  })
})
