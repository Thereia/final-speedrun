<script setup lang="ts">
import { computed, ref } from 'vue'
import type { QuizSetQuestion } from '../api/quiz-sets'
import { submitQuizAnswer } from '../api/quizzes'
import type { QuizType, SubmitAnswerResult } from '../api/quizzes'
import { difficultyLabel } from '../lib/quiz-labels'
import { questionSourceText } from '../lib/exam-import'

/**
 * 套卡里的一道题：题干 + 作答控件 + 结果。
 *
 * 状态留在组件自己身上（答案、是否在提交、上次结果），所以「再答一次」只是清自己，
 * 题目列表的其他题不受影响。统计刷新交给父页面（它才有整份详情）。
 *
 * 上次结果的**初值来自详情带回的 `question.latest_attempt`**：不这样刷新页面就
 * 会退回答题表单（先前只在内存里，刷新即丢），库里明明有记录。之后由提交返回覆盖。
 *
 * `quizType` 由父页面按套卡的 source 推出来：合表后题目没有类型列，
 * 老 submit 接口的 `quiz_type` 参数仍要传（§4：保留兼容）。
 */
const props = defineProps<{
  question: QuizSetQuestion
  notebookId: string
  quizType: QuizType
  /** 第几题（从 1 开始），只用于显示 */
  index: number
  /**
   * 这题对应的知识点短语（由页面按 `knowledge_point_id` 查好传进来）。
   * null 就是没有：题目照旧显示，不多一行灰字。
   */
  knowledgePoint?: string | null
}>()

const emit = defineEmits<{ answered: [] }>()

/** 结果面板要的几个字段：提交返回与详情里的 latest_attempt 是同一批值 */
type AnswerView = Pick<
  SubmitAnswerResult,
  'is_correct' | 'correct_answer' | 'user_answer' | 'attempt_number'
> & {
  /** 解析：提交响应直接带，刷新后从详情的 `question.explanation` 拿 */
  explanation: string | null
}

const answer = ref('')
const submitting = ref(false)
const error = ref<string | null>(null)
/**
 * 只在挂载时读一次 latest_attempt：题目对象在父页面静默刷新时会换新实例，
 * 若跟着 prop 变化走，「再答一次」刚回到表单就会被上一次的结果顶掉。
 */
const result = ref<AnswerView | null>(
  props.question.latest_attempt
    ? {
        ...props.question.latest_attempt,
        // 刷新后解析不在 latest_attempt 里（那是答题记录），在题目自己身上
        explanation: props.question.explanation ?? null,
      }
    : null,
)

/** 开始作答时刻：后端要 time_spent_seconds，只能在前端按时间差算 */
let startedAt = Date.now()

/** 选项可能是 null（填空题）：收敛成空数组，模板里永远能 v-for */
const options = computed(() => props.question.options ?? [])
/** 出处那一行（三级回退，判定在 lib/exam-import.ts）；没有就什么都不显示 */
const sourceText = computed(() => questionSourceText(props.question))
const isChoice = computed(() => options.value.length > 0)
const canSubmit = computed(() => !submitting.value && answer.value.trim().length > 0)

function messageOf(err: unknown, fallback: string): string {
  return err instanceof Error && err.message ? err.message : fallback
}

async function submit(): Promise<void> {
  if (!canSubmit.value) {
    return
  }
  submitting.value = true
  error.value = null
  try {
    const submitted = await submitQuizAnswer(props.notebookId, props.question.id, {
      quizType: props.quizType,
      answer: answer.value.trim(),
      timeSpentSeconds: Math.max(1, Math.round((Date.now() - startedAt) / 1000)),
    })
    result.value = {
      is_correct: submitted.is_correct,
      correct_answer: submitted.correct_answer,
      user_answer: submitted.user_answer,
      attempt_number: submitted.attempt_number,
      explanation: submitted.quiz?.explanation ?? null,
    }
    // 答过一次，这套的「已做 / 正确率」就变了：让页面重新拉一次详情
    emit('answered')
  } catch (err) {
    error.value = messageOf(err, '提交答案失败，请重试')
  } finally {
    submitting.value = false
  }
}

/** 再答一次：清掉上次结果并重新计时（后端按每题累加 attempt_number） */
function retry(): void {
  answer.value = ''
  result.value = null
  error.value = null
  startedAt = Date.now()
}
</script>

<template>
  <article class="quiz-set-question">
    <header class="quiz-set-question__head">
      <span class="quiz-set-question__index">第 {{ index }} 题</span>
      <!-- 一套 5 题全挂「未标注」是噪音：没有难度就不渲染这一格（§5.4） -->
      <span v-if="question.difficulty" class="quiz-set-question__tag">{{
        difficultyLabel(question.difficulty)
      }}</span>
      <span class="quiz-set-question__tag">{{ isChoice ? '选择题' : '填空题' }}</span>
      <!-- 这一题考的是哪个知识点：小字，缺了就不显示（老套卡没有） -->
      <span v-if="props.knowledgePoint" class="quiz-set-question__kp">
        {{ props.knowledgePoint }}
      </span>
      <!-- 出处（P2 §7）：按题出题的卷显示「来自第 3 题（第 2 问）」，按页的退回页码 -->
      <span v-if="sourceText" class="quiz-set-question__source">{{ sourceText }}</span>
    </header>

    <p class="quiz-set-question__text">{{ question.question }}</p>

    <div v-if="!result" class="quiz-set-question__form">
      <template v-if="isChoice">
        <button
          v-for="option in options"
          :key="option"
          type="button"
          class="quiz-set-question__option"
          :class="{ 'quiz-set-question__option--on': answer === option }"
          :aria-pressed="answer === option"
          @click="answer = option"
        >
          {{ option }}
        </button>
      </template>
      <textarea
        v-else
        v-model="answer"
        class="quiz-set-question__input"
        rows="3"
        placeholder="写下你的答案"
        aria-label="你的答案"
      />

      <p v-if="error" class="quiz-set-question__error" role="alert">{{ error }}</p>

      <button
        type="button"
        class="quiz-set-question__submit"
        :disabled="!canSubmit"
        @click="submit"
      >
        {{ submitting ? '提交中…' : '提交答案' }}
      </button>
    </div>

    <div v-else class="quiz-set-question__result">
      <p
        class="quiz-set-question__verdict"
        :class="
          result.is_correct
            ? 'quiz-set-question__verdict--right'
            : 'quiz-set-question__verdict--wrong'
        "
      >
        {{ result.is_correct ? '✓ 答对了' : '✗ 答错了' }}
      </p>
      <dl class="quiz-set-question__facts">
        <dt>标准答案</dt>
        <dd class="quiz-set-question__correct">{{ result.correct_answer }}</dd>
        <dt>你的答案</dt>
        <dd>{{ result.user_answer }}</dd>
        <dt>作答次数</dt>
        <dd class="quiz-set-question__attempt">第 {{ result.attempt_number }} 次</dd>
        <!-- 解析：老题没有，空就不渲染这一行（不摆一个「暂无」占位） -->
        <template v-if="result.explanation">
          <dt>解析</dt>
          <dd class="quiz-set-question__explanation">{{ result.explanation }}</dd>
        </template>
      </dl>
      <button type="button" class="quiz-set-question__again" @click="retry">再答一次</button>
    </div>
  </article>
</template>

<style scoped>
.quiz-set-question {
  padding: 14px 16px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background-color: var(--color-surface);
}

.quiz-set-question__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-bottom: 8px;
}

.quiz-set-question__index {
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
  font-weight: 600;
}

.quiz-set-question__tag {
  padding: 0 5px;
  border: 1px solid var(--color-border);
  border-radius: 4px;
  color: var(--color-text-muted);
  font-size: 11px;
  line-height: 1.55;
}

/* 知识点短语：比标签还轻一档，只在扫题时提供「这题考点」的定位 */
.quiz-set-question__kp {
  color: var(--color-text-faint);
  font-size: 11px;
}

/* 出处与知识点区分开：一个是「考什么」，一个是「出自哪一道题」 */
.quiz-set-question__source {
  color: var(--color-text-faint);
  font-size: 11px;
  opacity: 0.85;
}

.quiz-set-question__text {
  margin: 0 0 12px;
  font-size: var(--font-size-body);
  line-height: var(--line-height-body);
  white-space: pre-wrap;
}

.quiz-set-question__form {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.quiz-set-question__option {
  padding: 9px 12px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: var(--color-bg);
  color: var(--color-text);
  font-size: var(--font-size-ui);
  text-align: left;
}

.quiz-set-question__option:hover {
  border-color: var(--color-accent);
}

.quiz-set-question__option--on {
  border-color: var(--color-accent);
  background-color: var(--color-accent-soft);
  font-weight: 600;
}

.quiz-set-question__input {
  width: 100%;
  padding: 9px 10px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: var(--color-bg);
  color: var(--color-text);
  font-size: var(--font-size-ui);
  resize: vertical;
}

.quiz-set-question__input:focus {
  border-color: var(--color-accent);
  outline: none;
}

.quiz-set-question__error {
  margin: 0;
  color: var(--color-danger);
  font-size: var(--font-size-aux);
}

.quiz-set-question__submit {
  align-self: flex-start;
  margin-top: 2px;
  padding: 7px 16px;
  border: 0;
  border-radius: var(--radius-sm);
  background-color: var(--color-accent);
  color: var(--color-on-accent);
  font-size: var(--font-size-ui);
  font-weight: 600;
}

.quiz-set-question__submit:hover:not(:disabled) {
  background-color: var(--color-accent-hover);
}

.quiz-set-question__submit:disabled {
  cursor: not-allowed;
  opacity: 0.45;
}

.quiz-set-question__verdict {
  margin: 0 0 10px;
  font-size: var(--font-size-ui);
  font-weight: 600;
}

.quiz-set-question__verdict--right {
  color: var(--color-success);
}

.quiz-set-question__verdict--wrong {
  color: var(--color-danger);
}

.quiz-set-question__facts {
  display: grid;
  grid-template-columns: 72px minmax(0, 1fr);
  gap: 6px 10px;
  margin: 0;
  font-size: var(--font-size-ui);
}

.quiz-set-question__facts dt {
  color: var(--color-text-muted);
}

.quiz-set-question__facts dd {
  margin: 0;
  word-break: break-word;
}

.quiz-set-question__correct {
  color: var(--color-success);
}

.quiz-set-question__again {
  margin-top: 12px;
  padding: 6px 14px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: transparent;
  color: var(--color-text-muted);
  font-size: var(--font-size-ui);
}

.quiz-set-question__again:hover {
  color: var(--color-text);
}

@media (pointer: coarse) {
  .quiz-set-question__option,
  .quiz-set-question__submit,
  .quiz-set-question__again {
    min-height: 44px;
  }
}
</style>
