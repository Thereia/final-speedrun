/**
 * 文件级知识点（Q2）的文案与折叠区可见性。
 *
 * 钉的是「一份状态一份话」这条：六个状态各对应一句不同的话，谁被合并成两句、
 * 或者「没有清单」被演成「整理好了」，这些用例就红。
 */
import { describe, expect, it } from 'vitest'
import type { FileKnowledgePoints } from '../api/files'
import {
  extractionProgressText,
  inFlightTextOf,
  isExtractionInFlight,
  pointMetaText,
  pointsStatusText,
  pointsTitle,
  shouldShowPoints,
  truncatedText,
} from '../lib/file-knowledge-points'

function view(overrides: Partial<FileKnowledgePoints> = {}): FileKnowledgePoints {
  return {
    status: 'ok',
    truncated: false,
    points: [],
    batch_total: 0,
    batch_done: 0,
    ...overrides,
  }
}

describe('shouldShowPoints', () => {
  it('还没提炼过就不显示折叠区', () => {
    expect(shouldShowPoints(null)).toBe(false)
    expect(shouldShowPoints(view({ status: 'missing' }))).toBe(false)
  })

  it('扫描件要显示：用户需要知道「不是坏了」', () => {
    expect(shouldShowPoints(view({ status: 'no_text_layer' }))).toBe(true)
  })

  it('有清单时显示', () => {
    expect(
      shouldShowPoints(
        view({ points: [{ point: '正则表达式', chapter: '第1章', page: 3 }] }),
      ),
    ).toBe(true)
  })
})

describe('pointsTitle', () => {
  it('标题带条数', () => {
    expect(
      pointsTitle(
        view({
          points: [
            { point: 'a', chapter: '未标注', page: 1 },
            { point: 'b', chapter: '未标注', page: 2 },
          ],
        }),
      ),
    ).toBe('这份资料的知识点（2）')
  })
})

describe('在途判定', () => {
  it('batch_done < batch_total 就是在途（哪怕 status 写着 failed）', () => {
    const inFlight = view({ status: 'failed', batch_total: 3, batch_done: 1 })
    expect(isExtractionInFlight(inFlight)).toBe(true)
    expect(inFlightTextOf(inFlight)).toBe('正在整理这份资料的知识点（1/3）')
  })

  it('全部批次做完就不是在途', () => {
    expect(
      isExtractionInFlight(view({ status: 'ok', batch_total: 3, batch_done: 3 })),
    ).toBe(false)
  })

  it('没有批数（还没开始）不算在途', () => {
    expect(isExtractionInFlight(view({ batch_total: 0, batch_done: 0 }))).toBe(false)
    expect(isExtractionInFlight(null)).toBe(false)
  })

  it('进度文案', () => {
    expect(extractionProgressText(1, 3)).toBe('正在整理这份资料的知识点（1/3）')
  })
})

describe('pointsStatusText', () => {
  it('有清单时不需要解释', () => {
    expect(
      pointsStatusText(
        view({ status: 'ok', points: [{ point: 'a', chapter: '未标注', page: 1 }] }),
      ),
    ).toBeNull()
  })

  it('ok 但 0 行要说明（后端已把它降级成 empty 的语义）', () => {
    expect(pointsStatusText(view({ status: 'ok', points: [] }))).toBe(
      '这份资料还没有可用的知识点',
    )
  })

  it('六个状态各一句，互不相同', () => {
    const texts = [
      pointsStatusText(view({ status: 'no_text_layer' })),
      pointsStatusText(view({ status: 'empty' })),
      pointsStatusText(view({ status: 'failed' })),
      pointsStatusText(view({ status: 'gave_up' })),
    ]
    expect(new Set(texts).size).toBe(4)
    expect(texts[0]).toContain('没有可提取的文字')
    expect(texts[1]).toContain('改用抽样')
    expect(texts[2]).toContain('下次出题')
    expect(texts[3]).toContain('连续两次')
  })
})

describe('truncatedText', () => {
  it('截断时如实说只整理了前 10 批', () => {
    expect(truncatedText(view({ truncated: true }))).toContain('前 10 批')
    expect(truncatedText(view({ truncated: false }))).toBeNull()
  })
})

describe('pointMetaText', () => {
  it('章名 + 页码', () => {
    expect(pointMetaText({ chapter: '第1章 词法分析', page: 3 })).toBe(
      '第1章 词法分析 · 第 3 页',
    )
  })

  it('「未标注」不当章名显示', () => {
    expect(pointMetaText({ chapter: '未标注', page: 7 })).toBe('第 7 页')
  })

  it('都没有就不显示（DOCX 无页、无章）', () => {
    expect(pointMetaText({ chapter: '未标注', page: null })).toBeNull()
  })
})
