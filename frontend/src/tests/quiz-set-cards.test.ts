import { describe, expect, it } from 'vitest'
import {
  cardActionsOf,
  cardKindOf,
  failureCountTextOf,
  failureTextOf,
  formatSetTime,
  metaTextOf,
  progressTextOf,
} from '../lib/quiz-set-cards'
import type { QuizSet, QuizSetStatus } from '../api/quiz-sets'

function set(patch: Partial<QuizSet> = {}): QuizSet {
  return {
    id: 'set-1',
    notebook_id: 'nb-1',
    title: '课件自测',
    source: 'material',
    difficulty: 'medium',
    requested_count: 3,
    generated_count: 3,
    failed_count: 0,
    status: 'completed',
    origin: 'generated',
    error_message: null,
    auto_retries_used: 0,
    created_at: '2026-11-25T14:00:00Z',
    started_at: '2026-11-25T14:00:00Z',
    completed_at: '2026-11-25T14:03:00Z',
    // Q2：卡片按它查「这份资料的知识点有没有在整理」，夹具给空数组
    source_file_ids: [],
    ...patch,
  }
}

describe('套卡：状态 → 卡片类型', () => {
  it('§3 的六个状态落到四类卡片', () => {
    const expected: Record<QuizSetStatus, string> = {
      pending: 'generating',
      running: 'generating',
      completed: 'completed',
      partial: 'partial',
      failed: 'failed',
      interrupted: 'failed',
    }
    for (const [status, kind] of Object.entries(expected)) {
      expect(cardKindOf(set({ status: status as QuizSetStatus }))).toBe(kind)
    }
  })
})

describe('套卡：状态 → 可做的操作', () => {
  it('生成中不给任何操作（不阻塞用户做别的事）', () => {
    for (const status of ['pending', 'running'] as QuizSetStatus[]) {
      const actions = cardActionsOf(set({ status }))
      expect(Object.values(actions).some(Boolean)).toBe(false)
    }
  })

  it('completed / partial / failed / interrupted 各自的操作集合', () => {
    expect(cardActionsOf(set({ status: 'completed' }))).toEqual({
      open: true,
      rename: true,
      duplicate: true,
      fill: false,
      retry: false,
      remove: true,
    })
    expect(cardActionsOf(set({ status: 'partial' }))).toEqual({
      open: true,
      rename: true,
      duplicate: true,
      fill: true,
      retry: false,
      remove: true,
    })
    // 失败的没有题可做，也就没有「重练」：复制一份空套卡没有意义
    expect(cardActionsOf(set({ status: 'failed' }))).toEqual({
      open: false,
      rename: true,
      duplicate: false,
      fill: false,
      retry: true,
      remove: true,
    })
    // 中断的判断来源是扫描，用户能做的只有重试或删掉
    expect(cardActionsOf(set({ status: 'interrupted' }))).toEqual({
      open: false,
      rename: false,
      duplicate: false,
      fill: false,
      retry: true,
      remove: true,
    })
  })
})

describe('套卡：卡片文案', () => {
  it('灰卡给 已生成 x/y', () => {
    expect(progressTextOf(set({ status: 'running', generated_count: 1 }))).toBe('已生成 1/3')
  })

  it('正常卡是「N 题 · 难度 · MM-DD HH:mm」', () => {
    // 用本地时间构造再转 ISO，断言里就不会被时区差绊倒
    const local = new Date(2026, 10, 25, 22, 3)
    const text = metaTextOf(set({ generated_count: 5, completed_at: local.toISOString() }))
    expect(text).toBe('5 题 · 中等 · 11-25 22:03')
  })

  it('没有完成时刻就退回创建时刻，不留一格空白', () => {
    const local = new Date(2026, 0, 2, 9, 5)
    const text = metaTextOf(
      set({ generated_count: 2, completed_at: null, started_at: null, created_at: local.toISOString() }),
    )
    expect(text).toBe('2 题 · 中等 · 01-02 09:05')
  })

  it('难度为 null 时不拼难度（新卡没难度，写「中等」就是假信息）', () => {
    const local = new Date(2026, 10, 25, 22, 3)
    const text = metaTextOf(
      set({ generated_count: 5, difficulty: null, completed_at: local.toISOString() }),
    )
    expect(text).toBe('5 题 · 11-25 22:03')
  })

  it('失败卡用后端的短句；中断没有原因时用固定文案', () => {
    expect(failureTextOf(set({ status: 'failed', error_message: '没有可用资料' }))).toBe('没有可用资料')
    expect(failureTextOf(set({ status: 'failed', error_message: null }))).toBe('生成失败')
    expect(failureTextOf(set({ status: 'interrupted', error_message: null }))).toBe('上次生成中断')
  })

  it('部分失败卡给 y 道失败', () => {
    expect(failureCountTextOf(set({ status: 'partial', failed_count: 2 }))).toBe('2 道失败')
  })

  it('时间解析不了就返回空串，不把 Invalid Date 摆到界面上', () => {
    expect(formatSetTime('不是时间')).toBe('')
    expect(formatSetTime(null)).toBe('')
    expect(formatSetTime(undefined)).toBe('')
  })
})
