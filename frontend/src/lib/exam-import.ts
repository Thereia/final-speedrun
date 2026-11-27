import type { NotebookFile } from '../api/notebooks'
import type { QuizSetQuestion } from '../api/quiz-sets'

/**
 * 试卷导入（P2）的三处文案：文件详情那一行、卡片上的切题进度、题目的引用。
 *
 * 为什么收在一个纯函数模块里：同样的判断在三个组件里都要用（FilePanel / ArtifactRail /
 * QuizSetQuestion），各写一遍 `v-if` 一定会有一天不一致——「文件详情说已按题导入、
 * 卡片却还在整理」这种自相矛盾就是从这里来的。判定只写一份，模板只做渲染。
 *
 * 一条原则：**说不出来就什么都不说**。没切过的卷是「等下一条出题时整理」，不是
 * 「按页导入 0 页」；一题没有引用的老题也不编一个「第 1 页」。
 */

/** 文件详情那一行的两种句式：按题导入 / 按页导入 */
export function examImportText(file: NotebookFile): string | null {
  if (file.category !== 'exam') {
    return null
  }
  if (file.exam_layout === 'by_question') {
    const count = file.exam_question_count ?? 0
    // 切出 0 题却写着 by_question 是数据异常，退回「按页」那句更诚实
    return count > 0 ? `已按题导入 ${count} 题` : null
  }
  if (file.exam_layout === 'by_page') {
    const pages = file.exam_page_count ?? 0
    return pages > 0 ? `按页导入，共 ${pages} 页` : '按页导入'
  }
  // layout 为 null：还没切过（或切不动，等下一条出题时补切）→ 不摆一句假结论
  return null
}

/** 还没切过时的提示：告诉用户它会在下一次用这份卷出题时整理 */
export function examPendingText(file: NotebookFile): string | null {
  if (file.category !== 'exam' || file.exam_layout) {
    return null
  }
  return '下次用它出题时会整理成题目'
}

/**
 * 未归类比例高那一行（§5.3 / §7）。
 *
 * 阈值与后端同一口径（20%）：前端不自己发明一个数，也不逐字重算后端那句告警——
 * 后端只给「标了几道、没标几道」，这里只说结论。
 */
export function examUnclassifiedText(file: NotebookFile): string | null {
  if (file.category !== 'exam' || file.exam_layout !== 'by_question') {
    return null
  }
  const classified = file.exam_classified_count ?? 0
  const unclassified = file.exam_unclassified_count ?? 0
  const total = classified + unclassified
  if (total === 0 || unclassified / total <= 0.2) {
    return null
  }
  return `有 ${unclassified} 道题没对上知识点，这几道不会用来出题`
}

/** 卡片上的「正在整理试卷（2/4）」；没有在途的切题就不显示 */
export function examSplitText(
  progress: { done: number; total: number } | null | undefined,
): string | null {
  if (!progress || progress.total <= 0 || progress.done >= progress.total) {
    return null
  }
  return `正在整理试卷（${progress.done}/${progress.total}）`
}

/**
 * 一道题的出处（§3.6 的三级回退）：抄下来的标签 → 页码 → 什么都没有。
 *
 * 为什么标签优先：`quizzes.exam_question_id` 是 `ON DELETE SET NULL`，重切删旧题之后
 * 指针没了，而标签是写时抄的——「引用第 3 题」不会变成「（未知）」。
 * 中间那级（join `exam_question_id`）在后端已经展开成 `source_question_label`，
 * 前端不需要再查一次。
 */
export function questionSourceText(question: QuizSetQuestion): string | null {
  const label = question.source_question_label?.trim()
  if (label) {
    return `来自${label}`
  }
  const pages = (question.source_pages ?? []).filter(
    (page): page is number => typeof page === 'number',
  )
  if (pages.length > 0) {
    return `来自第 ${pages[0]} 页`
  }
  return null
}
