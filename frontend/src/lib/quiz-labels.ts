import type { QuizDifficulty, QuizItem } from '../api/quizzes'

/**
 * 题目集的中文文案与小工具。
 *
 * 左栏列表和做题弹层都要显示「难度 / 类型」，两处各写一份迟早不一致，收在这里。
 */

const DIFFICULTY_LABELS: Record<QuizDifficulty, string> = {
  easy: '简单',
  medium: '中等',
  hard: '困难',
}

/** 难度 → 中文；没标注难度时给「未标注」，不隐藏这一格（用户要知道缺什么） */
export function difficultyLabel(difficulty: QuizDifficulty | null): string {
  return difficulty ? DIFFICULTY_LABELS[difficulty] : '未标注'
}

/** 题目来源 → 中文（与 CONTEXT.md 的措辞一致：课件 / 试卷） */
export function typeLabel(quizType: QuizItem['quiz_type']): string {
  return quizType === 'past_exam_quiz' ? '试卷题' : '课件题'
}

/** 列表里只显示一行摘要：题干可能上千字，左栏放不下 */
export function truncate(text: string, max: number): string {
  const flat = text.replace(/\s+/g, ' ').trim()
  return flat.length > max ? `${flat.slice(0, max)}…` : flat
}

/** 选择题（有选项）还是填空题（没选项）：决定做题弹层用按钮还是输入框 */
export function isChoiceQuiz(quiz: QuizItem): boolean {
  return Array.isArray(quiz.options) && quiz.options.length > 0
}
