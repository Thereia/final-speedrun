import { describe, expect, it } from 'vitest'
import {
  examImportText,
  examPendingText,
  examUnclassifiedText,
  questionSourceText,
  referenceQuestionLabel,
  referenceQuestionsText,
} from '../lib/exam-import'
import type { ReferenceQuestion } from '../api/files'
import type { NotebookFile } from '../api/notebooks'
import type { QuizSetQuestion } from '../api/quiz-sets'

/**
 * P2 §7 / S5 的界面文案（B 面：判定只有一份，模板只做渲染）。
 *
 * 一条原则贯穿：**说不出来就什么都不说**。没切过的卷不摆「按页导入 0 页」，老题不编
 * 一个「第 1 页」，没有参考题就不摆一行空的「真题」——那是把「不知道」演成「知道」。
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
    quiz_type: 'fill_blank',
    question: '这题考什么？',
    difficulty: null,
    options: null,
    latest_attempt: null,
    knowledge_point_id: null,
    ...overrides,
  }
}

function reference(overrides: Partial<ReferenceQuestion> = {}): ReferenceQuestion {
  return {
    number: 3,
    sub_number: 2,
    page_from: 2,
    file_name: '2024期末.pdf',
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

  it('还没切过时不说假结论，也不承诺一个不会发生的时机', () => {
    // S5 之前那句是「下次用它出题时会整理成题目」——试卷不出题了，那句话成了假的
    const pending = file({ exam_layout: null })
    expect(examImportText(pending)).toBeNull()
    expect(examPendingText(pending)).toBe('还没整理成题目')
    expect(examPendingText(pending)).not.toContain('出题')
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
    ).toBe('有 3 道题没对上知识点，这几道不会出现在参考题里')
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

describe('题目的出处（S5 起只有页码一级）', () => {
  it('有页码就说第几页', () => {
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

describe('知识点的参考题', () => {
  it('一道题：真题 + 卷名（去扩展名）+ 第几题(第几问)', () => {
    expect(referenceQuestionLabel(reference())).toBe('真题 2024期末 第 3 题(2)')
  })

  it('没有小问时不写 (0)：那是把库里的「没有小问」泄漏到界面', () => {
    expect(referenceQuestionLabel(reference({ sub_number: 0 }))).toBe(
      '真题 2024期末 第 3 题',
    )
  })

  it('文件被删了（file_name 是 null）就只给题号', () => {
    expect(referenceQuestionLabel(reference({ file_name: null }))).toBe('真题 第 3 题(2)')
  })

  it('多道题用 · 连起来', () => {
    expect(
      referenceQuestionsText([
        reference(),
        reference({ number: 5, sub_number: 0, file_name: '2023期中.docx' }),
      ]),
    ).toBe('真题 2024期末 第 3 题(2) · 真题 2023期中 第 5 题')
  })

  it('没有参考题就是 null（老知识点 / 没切过卷 / 没标过都不摆空行）', () => {
    expect(referenceQuestionsText([])).toBeNull()
    expect(referenceQuestionsText(undefined)).toBeNull()
    expect(referenceQuestionsText(null)).toBeNull()
  })

  it('题号不是正数的条目跳过，不编一个「第 0 题」', () => {
    expect(referenceQuestionsText([reference({ number: 0 })])).toBeNull()
  })
})
