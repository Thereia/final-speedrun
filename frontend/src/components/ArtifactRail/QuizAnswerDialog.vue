<script lang="ts">
let dialogIdSeed = 0
</script>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { submitQuizAnswer } from '../../api/quizzes'
import type { QuizItem, SubmitAnswerResult } from '../../api/quizzes'
import { difficultyLabel, isChoiceQuiz, typeLabel } from '../../lib/quiz-labels'

/**
 * 做题弹层：题干 + 作答控件 + 结果。
 *
 * 由父组件用 `v-if` 控制挂载，所以这里的 quiz 一定是选中的那一题，
 * 关闭再打开是新的组件实例，作答状态不会残留。
 */
const props = defineProps<{ quiz: QuizItem; notebookId: string }>()
const emit = defineEmits<{ close: [] }>()

const uid = `quiz-answer-${++dialogIdSeed}`
const titleId = `${uid}-title`

const answer = ref('')
const submitting = ref(false)
const error = ref<string | null>(null)
const result = ref<SubmitAnswerResult | null>(null)

/** 开工时刻：后端要 time_spent_seconds，只能在前端按打开弹层的时间差算 */
let startedAt = Date.now()

/** 选项可能是 null（填空题）：收敛成空数组，模板里永远能 v-for */
const options = computed(() => props.quiz.options ?? [])
const isChoice = computed(() => isChoiceQuiz(props.quiz))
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
    result.value = await submitQuizAnswer(props.notebookId, props.quiz.id, {
      quizType: props.quiz.quiz_type,
      answer: answer.value.trim(),
      timeSpentSeconds: Math.max(1, Math.round((Date.now() - startedAt) / 1000)),
    })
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
  <Teleport to="body">
    <div class="quiz-answer" @keydown.esc.stop.prevent="emit('close')">
      <div class="quiz-answer__panel" role="dialog" aria-modal="true" :aria-labelledby="titleId">
        <header class="quiz-answer__head">
          <h2 :id="titleId" class="quiz-answer__title">做题</h2>
          <button type="button" class="quiz-answer__close" aria-label="关闭" @click="emit('close')">
            ✕
          </button>
        </header>

        <p class="quiz-answer__meta">
          {{ typeLabel(quiz.quiz_type) }} · {{ difficultyLabel(quiz.difficulty) }} ·
          {{ isChoice ? '选择题' : '填空题' }}
        </p>
        <p class="quiz-answer__question">{{ quiz.question }}</p>

        <div v-if="!result" class="quiz-answer__form">
          <template v-if="isChoice">
            <button
              v-for="option in options"
              :key="option"
              type="button"
              class="quiz-answer__option"
              :class="{ 'quiz-answer__option--on': answer === option }"
              :aria-pressed="answer === option"
              @click="answer = option"
            >
              {{ option }}
            </button>
          </template>
          <textarea
            v-else
            v-model="answer"
            class="quiz-answer__input"
            rows="4"
            placeholder="写下你的答案"
            aria-label="你的答案"
          />

          <p v-if="error" class="quiz-answer__error" role="alert">{{ error }}</p>

          <button
            type="button"
            class="quiz-answer__submit"
            :disabled="!canSubmit"
            @click="submit"
          >
            {{ submitting ? '提交中…' : '提交答案' }}
          </button>
        </div>

        <div v-else class="quiz-answer__result">
          <p
            class="quiz-answer__verdict"
            :class="
              result.is_correct ? 'quiz-answer__verdict--right' : 'quiz-answer__verdict--wrong'
            "
          >
            {{ result.is_correct ? '✓ 答对了' : '✗ 答错了' }}
          </p>
          <dl class="quiz-answer__facts">
            <dt>标准答案</dt>
            <dd class="quiz-answer__correct">{{ result.correct_answer }}</dd>
            <dt>你的答案</dt>
            <dd>{{ result.user_answer }}</dd>
            <dt>作答次数</dt>
            <dd class="quiz-answer__attempt">第 {{ result.attempt_number }} 次</dd>
          </dl>
          <div class="quiz-answer__actions">
            <button type="button" class="quiz-answer__button" @click="retry">再答一次</button>
            <button
              type="button"
              class="quiz-answer__button quiz-answer__button--primary"
              @click="emit('close')"
            >
              关闭
            </button>
          </div>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.quiz-answer {
  position: fixed;
  inset: 0;
  z-index: 100;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
  background-color: var(--color-overlay);
}

.quiz-answer__panel {
  width: min(560px, 100%);
  max-height: 82vh;
  overflow: auto;
  padding: 20px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background-color: var(--color-surface);
  box-shadow: var(--shadow-overlay);
}

.quiz-answer__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.quiz-answer__title {
  margin: 0;
  font-size: var(--font-size-title);
  font-weight: 600;
}

.quiz-answer__close {
  width: 26px;
  height: 26px;
  border: 0;
  border-radius: var(--radius-sm);
  background: none;
  color: var(--color-text-muted);
}

.quiz-answer__close:hover {
  background-color: var(--color-surface-2);
  color: var(--color-text);
}

.quiz-answer__meta {
  margin: 6px 0 10px;
  color: var(--color-text-faint);
  font-size: var(--font-size-aux);
}

.quiz-answer__question {
  margin: 0 0 16px;
  font-size: var(--font-size-body);
  line-height: var(--line-height-body);
  white-space: pre-wrap;
}

.quiz-answer__form {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.quiz-answer__option {
  padding: 9px 12px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: var(--color-bg);
  color: var(--color-text);
  font-size: var(--font-size-ui);
  text-align: left;
}

.quiz-answer__option:hover {
  border-color: var(--color-accent);
}

.quiz-answer__option--on {
  border-color: var(--color-accent);
  background-color: var(--color-accent-soft);
  font-weight: 600;
}

.quiz-answer__input {
  width: 100%;
  padding: 9px 10px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: var(--color-bg);
  color: var(--color-text);
  font-size: var(--font-size-ui);
  resize: vertical;
}

.quiz-answer__input:focus {
  border-color: var(--color-accent);
  outline: none;
}

.quiz-answer__error {
  margin: 0;
  color: var(--color-danger);
  font-size: var(--font-size-aux);
}

.quiz-answer__submit {
  align-self: flex-start;
  margin-top: 6px;
  padding: 8px 18px;
  border: 0;
  border-radius: var(--radius-sm);
  background-color: var(--color-accent);
  color: var(--color-on-accent);
  font-size: var(--font-size-ui);
  font-weight: 600;
}

.quiz-answer__submit:hover:not(:disabled) {
  background-color: var(--color-accent-hover);
}

.quiz-answer__submit:disabled {
  cursor: not-allowed;
  opacity: 0.45;
}

.quiz-answer__verdict {
  margin: 0 0 12px;
  font-size: var(--font-size-ui);
  font-weight: 600;
}

.quiz-answer__verdict--right {
  color: var(--color-success);
}

.quiz-answer__verdict--wrong {
  color: var(--color-danger);
}

.quiz-answer__facts {
  display: grid;
  grid-template-columns: 72px minmax(0, 1fr);
  gap: 6px 10px;
  margin: 0;
  font-size: var(--font-size-ui);
}

.quiz-answer__facts dt {
  color: var(--color-text-muted);
}

.quiz-answer__facts dd {
  margin: 0;
  word-break: break-word;
}

.quiz-answer__correct {
  color: var(--color-success);
}

.quiz-answer__actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 18px;
}

.quiz-answer__button {
  padding: 7px 16px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: transparent;
  color: var(--color-text-muted);
  font-size: var(--font-size-ui);
}

.quiz-answer__button:hover {
  color: var(--color-text);
}

.quiz-answer__button--primary {
  border-color: transparent;
  background-color: var(--color-accent);
  color: var(--color-on-accent);
  font-weight: 600;
}

.quiz-answer__button--primary:hover {
  background-color: var(--color-accent-hover);
}

@media (pointer: coarse) {
  .quiz-answer__option,
  .quiz-answer__submit,
  .quiz-answer__button {
    min-height: 44px;
  }
}
</style>
