import type { QuizDifficulty } from '../api/quizzes'
import type { QuizKind } from '../api/quiz-sets'

/**
 * 难度与题型的中文文案。
 *
 * 套卡（左栏、详情页）和做题控件都要显示它们，两处各写一份迟早不一致，收在这里。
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

/**
 * 题型 → 中文（题头那一格）。
 *
 * 只看 `quiz_type`，不再按 `options` 有无猜：填空与简答都是没有选项的，
 * 猜出来两者一模一样（spec-q4 §6.1）。
 */
const KIND_LABELS: Record<QuizKind, string> = {
  single_choice: '选择题',
  fill_blank: '填空题',
  short_answer: '简答题',
}

export function quizKindLabel(kind: QuizKind): string {
  return KIND_LABELS[kind]
}
