import type { ReferenceQuestion } from '../api/files'
import type { NotebookFile } from '../api/notebooks'
import type { QuizSetQuestion } from '../api/quiz-sets'

/**
 * 试卷相关的四处文案：文件详情那一行、未归类告警、一道题的出处、知识点的参考题。
 *
 * 为什么收在一个纯函数模块里：同样的判断在多个组件里都要用（FilePanel / ArtifactRail /
 * QuizSetQuestion / QuizSetDetail），各写一遍 `v-if` 一定会有一天不一致。判定只写
 * 一份，模板只做渲染。
 *
 * 一条原则：**说不出来就什么都不说**。没切过的卷是「等下一条出题时整理」，不是
 * 「按页导入 0 页」；一题没有引用的老题也不编一个「第 1 页」。
 *
 * S5 之后试卷不再出题，所以这一层的语义从「题从卷来」变成「这个点考过什么」：
 * 卡片上的切题进度（`examSplitText`）跟着 `exam_split` 字段一起删了，题目出处退化为
 * 页码（题目行上的「第 3 题（第 2 问）」两个指针列在迁移 029 里删掉了）。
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
  // layout 为 null：还没切过（或切不动）→ 不摆一句假结论
  return null
}

/**
 * 还没切过时的提示。
 *
 * S5 之前是「下次用它出题时会整理成题目」——那句话现在是假的（试卷不出题了）。
 * 真相是两个入口：新卷由上传后台切，存量靠一次性脚本；打开知识点清单时才会再碰这份
 * 卷（挂参考题）。所以这里只说「还没整理成题目」，不承诺一个不会发生的时机。
 */
export function examPendingText(file: NotebookFile): string | null {
  if (file.category !== 'exam' || file.exam_layout) {
    return null
  }
  return '还没整理成题目'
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
  return `有 ${unclassified} 道题没对上知识点，这几道不会出现在参考题里`
}

/**
 * 一道题的出处：页码 → 什么都没有。
 *
 * S5 之后只有这一级：`quizzes.source_pages` 的页码。老试卷卡的题与课件题同一个口径
 * （它们的题本来也都是按页出的，页码比「第 3 题（第 2 问）」更准）。
 */
export function questionSourceText(question: QuizSetQuestion): string | null {
  const pages = (question.source_pages ?? []).filter(
    (page): page is number => typeof page === 'number',
  )
  if (pages.length > 0) {
    return `来自第 ${pages[0]} 页`
  }
  return null
}

/** 卷名去掉扩展名：`2024期末.pdf` → `2024期末`（界面上不摆「.pdf」这种实现细节） */
function titleOf(fileName: string | null): string {
  const name = (fileName ?? '').trim()
  if (!name) {
    return ''
  }
  return name.replace(/\.(pdf|docx|md|markdown|txt)$/i, '')
}

/**
 * 一道参考题的引文：`真题 2024 第 3 题(2)`。
 *
 * `sub_number` 为 0 表示这道题没有小问，那就只写「第 3 题」——写「第 3 题(0)」是把
 * 数据库的「没有小问」编码泄漏到界面上。
 */
export function referenceQuestionLabel(question: ReferenceQuestion): string {
  const title = titleOf(question.file_name)
  const where = question.sub_number > 0
    ? `第 ${question.number} 题(${question.sub_number})`
    : `第 ${question.number} 题`
  return title ? `真题 ${title} ${where}` : `真题 ${where}`
}

/**
 * 一个知识点的参考题（最多 3 条）：`真题 2024 第 3 题(2) · 真题 2023 第 5 题`。
 *
 * 没有参考题时返回 null（模板据此不渲染那一行）：老知识点、没切过卷、没标过都会走到
 * 这里，摆一行空的「真题」只会让人以为数据丢了。
 */
export function referenceQuestionsText(
  questions: ReferenceQuestion[] | null | undefined,
): string | null {
  const list = (questions ?? []).filter((item) => item && item.number > 0)
  if (list.length === 0) {
    return null
  }
  return list.map(referenceQuestionLabel).join(' · ')
}
