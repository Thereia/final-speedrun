import { describe, expect, it } from 'vitest'
import {
  examImportText,
  examPendingText,
  examSplitText,
  examUnclassifiedText,
  questionSourceText,
} from '../lib/exam-import'
import type { NotebookFile } from '../api/notebooks'
import type { QuizSetQuestion } from '../api/quiz-sets'

/**
 * P2 §7 的三处界面文案（B 面：判定只有一份，模板只做渲染）。
 *
 * 一条原则贯穿：**说不出来就什么都不说**。没切过的卷不摆「按页导入 0 页」，老题不编
 * 一个「第 1 页」——那是把「不知道」演成「知道」。
 */

function file(overrides: Partial<NotebookFile> = {}): NotebookFile {
  return {
    file_id: 'f1',
    title: '期中试卷.pdf',
    doc_type: 'pdf',
    category: 'exam',
    chunk_count: 0,
    added_at: '2026-11-27T10:00:00Z',
    ...overrides,
  }
}

function question(overrides: Partial<QuizSetQuestion> = {}): QuizSetQuestion {
  return {
    id: 'q1',
    question: '这题考什么？',
    difficulty: null,
    options: null,
    latest_attempt: null,
    knowledge_point_id: null,
    ...overrides,
  }
}

describe('文件详情的导入结果那一行', () => {
  it('按题导入时报题数', () => {
    expect(
      examImportText(
        file({ exam_layout: 'by_question', exam_question_count: 12 }),
      ),
    ).toBe('已按题导入 12 题')
  })

  it('按页导入时报页数', () => {
    expect(
      examImportText(file({ exam_layout: 'by_page', exam_page_count: 5 })),
    ).toBe('按页导入，共 5 页')
  })

  it('还没切过时不说假结论，只说下一次会整理', () => {
    const pending = file({ exam_layout: null })
    expect(examImportText(pending)).toBeNull()
    expect(examPendingText(pending)).toBe('下次用它出题时会整理成题目')
  })

  it('课件没有这一行', () => {
    expect(examImportText(file({ category: 'material' }))).toBeNull()
    expect(examPendingText(file({ category: 'material' }))).toBeNull()
  })

  it('by_question 却 0 道题时不硬报 0', () => {
    expect(
      examImportText(file({ exam_layout: 'by_question', exam_question_count: 0 })),
    ).toBeNull()
  })
})

describe('未归类比例那一行', () => {
  it('超过 20% 才提示', () => {
    expect(
      examUnclassifiedText(
        file({
          exam_layout: 'by_question',
          exam_classified_count: 9,
          exam_unclassified_count: 3,
        }),
      ),
    ).toBe('有 3 道题没对上知识点，这几道不会用来出题')
  })

  it('刚好 20% 不提示（阈值与后端同一口径：> 20%）', () => {
    expect(
      examUnclassifiedText(
        file({
          exam_layout: 'by_question',
          exam_classified_count: 8,
          exam_unclassified_count: 2,
        }),
      ),
    ).toBeNull()
  })

  it('还没分类过（两个数都是 0）不提示', () => {
    expect(
      examUnclassifiedText(file({ exam_layout: 'by_question' })),
    ).toBeNull()
  })
})

describe('卡片上的切题进度', () => {
  it('还没切完时给（2/4）', () => {
    expect(examSplitText({ done: 2, total: 4 })).toBe('正在整理试卷（2/4）')
  })

  it('切完了就不再显示（那时卡片该说已生成 x/y）', () => {
    expect(examSplitText({ done: 4, total: 4 })).toBeNull()
    expect(examSplitText(null)).toBeNull()
    expect(examSplitText({ done: 0, total: 0 })).toBeNull()
  })
})

describe('题目的出处（三级回退）', () => {
  it('有标签就用标签（重切删掉题目行之后它还在）', () => {
    expect(
      questionSourceText(
        question({ source_question_label: '第 3 题（第 2 问）', source_pages: [2] }),
      ),
    ).toBe('来自第 3 题（第 2 问）')
  })

  it('没有标签退回页码（按页出题的卷）', () => {
    expect(questionSourceText(question({ source_pages: [2] }))).toBe('来自第 2 页')
  })

  it('页码里有 null 时取第一个真页码', () => {
    expect(
      questionSourceText(question({ source_pages: [null, 3] })),
    ).toBe('来自第 3 页')
  })

  it('两者都没有就什么都不说（老题没有被编造出处）', () => {
    expect(questionSourceText(question())).toBeNull()
    expect(questionSourceText(question({ source_pages: [null] }))).toBeNull()
  })
})
