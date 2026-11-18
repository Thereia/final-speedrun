import type { Message } from '../types'

/**
 * 会话导出：只导出消息的 markdown 正文。
 *
 * 刻意不碰界面 DOM，也不带 knowledge_points / sources / selected_tools：
 * 导出的是「可以贴进笔记里继续用」的对话，标签与检索片段的元信息属于界面，
 * 混进来只是噪音。
 */

export const FALLBACK_TITLE = '未命名会话'

/** 文件名最长字符数（留出时间戳与后缀的余量） */
const MAX_TITLE_CHARS = 60

function pad(value: number): string {
  return String(value).padStart(2, '0')
}

/**
 * 会话标题：优先用会话列表里的标题，没有就用第一句提问截断。
 * 新会话（刚发出第一问、列表还没回来）也能导出一个像样的名字。
 */
export function conversationTitle(
  title: string | null | undefined,
  messages: Message[],
): string {
  const trimmed = (title ?? '').trim()
  if (trimmed.length > 0) {
    return trimmed
  }
  const firstQuestion = messages.find(
    (message) => message.role === 'user' && message.content.trim().length > 0,
  )
  const derived = firstQuestion?.content.trim().slice(0, 30) ?? ''
  return derived.length > 0 ? derived : FALLBACK_TITLE
}

/** 本地时间 `YYYY-MM-DD HH:mm`；解析不了返回空串，不要往导出文件里塞 Invalid Date */
export function formatExportedAt(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) {
    return ''
  }
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(
    date.getHours(),
  )}:${pad(date.getMinutes())}`
}

function roleLabel(role: Message['role']): string {
  return role === 'user' ? '用户' : '助手'
}

/**
 * 拼出导出用的 Markdown：标题 + 每条消息的「角色 / 时间 / 正文」。
 * 没有正文的消息（流式占位、取消后的空回答）不占一行。
 */
export function buildConversationMarkdown(title: string, messages: Message[]): string {
  const contents = messages.filter((message) => message.content.trim().length > 0)
  const blocks: string[] = [`# ${title}`]

  for (const message of contents) {
    const heading = [roleLabel(message.role), formatExportedAt(message.timestamp)]
      .filter((part) => part.length > 0)
      .join(' · ')
    blocks.push(`## ${heading}`, message.content.trim())
  }

  return `${blocks.join('\n\n')}\n`
}

/** 文件名：`会话标题-YYYYMMDD.md`；标题里的路径分隔符等会破坏文件名的字符换成下划线 */
export function exportFileName(title: string, date: Date = new Date()): string {
  const safeTitle =
    title
      // eslint-disable-next-line no-control-regex
      .replace(/[\\/:*?"<>|\u0000-\u001f]/g, '_')
      .replace(/\s+/g, ' ')
      .trim()
      .slice(0, MAX_TITLE_CHARS)
      .trim() || FALLBACK_TITLE
  const stamp = `${date.getFullYear()}${pad(date.getMonth() + 1)}${pad(date.getDate())}`
  return `${safeTitle}-${stamp}.md`
}

/** 触发下载：Blob + a[download]，不需要后端参与 */
export function downloadMarkdown(fileName: string, markdown: string): void {
  const blob = new Blob([markdown], { type: 'text/markdown;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = fileName
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  // 立刻 revoke 在部分浏览器会打断下载，挪到下一轮事件循环
  setTimeout(() => URL.revokeObjectURL(url), 0)
}
