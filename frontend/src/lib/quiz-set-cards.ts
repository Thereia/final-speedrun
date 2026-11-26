import type { QuizSet, QuizSetStatus } from '../api/quiz-sets'
import { difficultyLabel } from './quiz-labels'

/**
 * 套卡的领域模型：状态 → 卡片类型 / 能做什么。
 *
 * §3 那张表（状态 × 卡片 × 可做的操作）只有一份，写在这里而不是散在模板的 v-if 里：
 * 加一个状态时只改这两张表，卡片和按钮不会各漏一处。
 */

/** §5.1 的四类卡片（灰卡 / 正常卡 / 部分失败卡 / 失败卡） */
export type QuizSetCardKind = 'generating' | 'completed' | 'partial' | 'failed'

const CARD_KIND: Record<QuizSetStatus, QuizSetCardKind> = {
  pending: 'generating',
  running: 'generating',
  completed: 'completed',
  partial: 'partial',
  failed: 'failed',
  // 中断只能由启动扫描判定，用户视角和失败一样：给原因 + 重试
  interrupted: 'failed',
}

export function cardKindOf(set: QuizSet): QuizSetCardKind {
  return CARD_KIND[set.status]
}

/** §3「可做的操作」一列，逐状态抄下来 */
export interface QuizSetCardActions {
  /** 打开详情页做题 */
  open: boolean
  rename: boolean
  /** 重练：复制成新套卡，不调 LLM */
  duplicate: boolean
  /** 补全失败的题 */
  fill: boolean
  /** 重试（failed / interrupted） */
  retry: boolean
  remove: boolean
}

const NONE: QuizSetCardActions = {
  open: false,
  rename: false,
  duplicate: false,
  fill: false,
  retry: false,
  remove: false,
}

const CARD_ACTIONS: Record<QuizSetStatus, QuizSetCardActions> = {
  // 生成中不阻塞用户做别的事：不给任何操作，免得点了也是空转
  pending: NONE,
  running: NONE,
  completed: { ...NONE, open: true, rename: true, duplicate: true, remove: true },
  partial: { ...NONE, open: true, rename: true, duplicate: true, fill: true, remove: true },
  failed: { ...NONE, retry: true, rename: true, remove: true },
  interrupted: { ...NONE, retry: true, remove: true },
}

export function cardActionsOf(set: QuizSet): QuizSetCardActions {
  return CARD_ACTIONS[set.status]
}

/** 灰卡上的 `已生成 x/y` */
export function progressTextOf(set: QuizSet): string {
  return `已生成 ${set.generated_count}/${set.requested_count}`
}

/**
 * 正常卡的 `N 题 · 难度 · MM-DD HH:mm`。
 *
 * 时间取完成时刻：没完成（少一列）就退回开始 / 创建时刻，
 * 卡片上永远有个能排序的时间，不显示空白。
 */
export function metaTextOf(set: QuizSet): string {
  const when = formatSetTime(set.completed_at ?? set.started_at ?? set.created_at)
  const parts = [`${set.generated_count} 题`]
  // 新卡没有难度（§5）：不拼这一格，而不是挂一个「未标注」的噪音
  if (set.difficulty) {
    parts.push(difficultyLabel(set.difficulty))
  }
  if (when) {
    parts.push(when)
  }
  return parts.join(' · ')
}

/** 失败卡的原因短句：后端给什么说什么，中断没有原因时用 §3 的固定文案 */
export function failureTextOf(set: QuizSet): string {
  const message = set.error_message?.trim()
  if (message) {
    return message
  }
  return set.status === 'interrupted' ? '上次生成中断' : '生成失败'
}

/** 部分失败卡的 `y 道失败` */
export function failureCountTextOf(set: QuizSet): string {
  return `${set.failed_count} 道失败`
}

/** ISO 时间 → `MM-DD HH:mm`（本地时区）；解析不了就返回空串，别把 Invalid Date 摆到界面上 */
export function formatSetTime(iso: string | null | undefined): string {
  if (!iso) {
    return ''
  }
  const time = Date.parse(iso)
  if (Number.isNaN(time)) {
    return ''
  }
  const date = new Date(time)
  const pad = (value: number): string => String(value).padStart(2, '0')
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}
