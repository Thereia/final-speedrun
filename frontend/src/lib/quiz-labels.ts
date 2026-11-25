import type { QuizDifficulty } from '../api/quizzes'

/**
 * 难度的中文文案。
 *
 * 套卡（左栏、详情页）和做题控件都要显示难度，两处各写一份迟早不一致，收在这里。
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
