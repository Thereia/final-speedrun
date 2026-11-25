<script lang="ts">
/** 同页面可能同时开多个弹层，用模块级递增 id 保证 aria 关联不串（同 TextInputDialog） */
let dialogIdSeed = 0
</script>

<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import type { CreateQuizSetOptions, QuizSetSource } from '../../api/quiz-sets'
import type { QuizDifficulty } from '../../api/quizzes'
import { QUIZ_SET_MAX_COUNT, QUIZ_SET_MIN_COUNT } from '../../stores/quizSets'

/**
 * 生成试题集表单：只有「数量 / 难度 / 来源」三项（§4 的 POST /quiz-sets 入参）。
 *
 * 用「来源」而不是「类型」：合表后题目不再分类，课件题 / 试卷题的区别落在套卡上；
 * 少了这一项就永远生成不出试卷题，那条路径等于死的。
 */
const props = defineProps<{ open: boolean; submitting: boolean }>()
const emit = defineEmits<{ confirm: [options: CreateQuizSetOptions]; cancel: [] }>()

interface Option<T> {
  value: T
  label: string
}

const DIFFICULTIES: Option<QuizDifficulty>[] = [
  { value: 'easy', label: '简单' },
  { value: 'medium', label: '中等' },
  { value: 'hard', label: '困难' },
]

const SOURCES: Option<QuizSetSource>[] = [
  { value: 'material', label: '课件' },
  { value: 'past_exam', label: '试卷' },
]

const DEFAULT_COUNT = 5

const uid = `quiz-generate-${++dialogIdSeed}`
const titleId = `${uid}-title`

const count = ref<number>(DEFAULT_COUNT)
const difficulty = ref<QuizDifficulty>('medium')
const source = ref<QuizSetSource>('material')

/**
 * 输入框里可能是空串或超界值（用户正在打字），提交时再夹到区间，
 * 边打边纠正会让输入框自己跳数字。
 */
const normalizedCount = computed(() => {
  const value = Math.round(Number(count.value))
  if (!Number.isFinite(value)) {
    return DEFAULT_COUNT
  }
  return Math.min(QUIZ_SET_MAX_COUNT, Math.max(QUIZ_SET_MIN_COUNT, value))
})

function onConfirm(): void {
  if (props.submitting) {
    return
  }
  emit('confirm', {
    count: normalizedCount.value,
    difficulty: difficulty.value,
    source: source.value,
  })
}

// 每次打开都回到默认值：上次关掉时的选择不该偷偷留着
watch(
  () => props.open,
  (open) => {
    if (!open) {
      return
    }
    count.value = DEFAULT_COUNT
    difficulty.value = 'medium'
    source.value = 'material'
    void nextTick(() => {
      const input = document.getElementById(`${uid}-count`)
      if (input instanceof HTMLInputElement) {
        input.focus()
        input.select()
      }
    })
  },
)
</script>

<template>
  <Teleport to="body">
    <div v-if="props.open" class="quiz-generate" @keydown.esc.stop.prevent="emit('cancel')">
      <div class="quiz-generate__panel" role="dialog" aria-modal="true" :aria-labelledby="titleId">
        <h2 :id="titleId" class="quiz-generate__title">生成试题集</h2>
        <p class="quiz-generate__hint">
          按当前笔记本的资料出一道套题，生成期间可以继续做别的事。
        </p>

        <label class="quiz-generate__label" :for="`${uid}-count`">
          数量（{{ QUIZ_SET_MIN_COUNT }}–{{ QUIZ_SET_MAX_COUNT }}）
        </label>
        <input
          :id="`${uid}-count`"
          v-model.number="count"
          class="quiz-generate__count"
          type="number"
          :min="QUIZ_SET_MIN_COUNT"
          :max="QUIZ_SET_MAX_COUNT"
          step="1"
        />

        <span class="quiz-generate__label">难度</span>
        <div class="quiz-generate__row" role="group" aria-label="难度">
          <button
            v-for="option in DIFFICULTIES"
            :key="option.value"
            type="button"
            class="quiz-generate__choice quiz-generate__difficulty"
            :class="{ 'quiz-generate__choice--on': difficulty === option.value }"
            :aria-pressed="difficulty === option.value"
            @click="difficulty = option.value"
          >
            {{ option.label }}
          </button>
        </div>

        <span class="quiz-generate__label">来源</span>
        <div class="quiz-generate__row" role="group" aria-label="来源">
          <button
            v-for="option in SOURCES"
            :key="option.value"
            type="button"
            class="quiz-generate__choice quiz-generate__source"
            :class="{ 'quiz-generate__choice--on': source === option.value }"
            :aria-pressed="source === option.value"
            @click="source = option.value"
          >
            {{ option.label }}
          </button>
        </div>

        <div class="quiz-generate__actions">
          <button type="button" class="quiz-generate__button" @click="emit('cancel')">
            取消
          </button>
          <button
            type="button"
            class="quiz-generate__button quiz-generate__button--confirm quiz-generate__confirm"
            :disabled="props.submitting"
            @click="onConfirm"
          >
            {{ props.submitting ? '提交中…' : '开始生成' }}
          </button>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.quiz-generate {
  position: fixed;
  inset: 0;
  z-index: 100;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
  background-color: var(--color-overlay);
}

.quiz-generate__panel {
  width: min(360px, 100%);
  padding: 20px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background-color: var(--color-surface);
  box-shadow: var(--shadow-overlay);
}

.quiz-generate__title {
  margin: 0 0 6px;
  font-size: var(--font-size-title);
  font-weight: 600;
}

.quiz-generate__hint {
  margin: 0 0 14px;
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
}

.quiz-generate__label {
  display: block;
  margin: 12px 0 6px;
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
}

.quiz-generate__count {
  width: 88px;
  padding: 6px 8px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: var(--color-bg);
  color: var(--color-text);
  font-size: var(--font-size-ui);
}

.quiz-generate__count:focus {
  border-color: var(--color-accent);
  outline: none;
}

.quiz-generate__row {
  display: flex;
  gap: 8px;
}

.quiz-generate__choice {
  padding: 6px 12px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: transparent;
  color: var(--color-text-muted);
  font-size: var(--font-size-ui);
}

.quiz-generate__choice:hover {
  border-color: var(--color-accent);
  color: var(--color-text);
}

.quiz-generate__choice--on {
  border-color: var(--color-accent);
  background-color: var(--color-accent-soft);
  color: var(--color-text);
  font-weight: 600;
}

.quiz-generate__actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 20px;
}

.quiz-generate__button {
  padding: 7px 16px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: transparent;
  color: var(--color-text-muted);
  font-size: var(--font-size-ui);
}

.quiz-generate__button:hover {
  color: var(--color-text);
}

.quiz-generate__button--confirm {
  border-color: transparent;
  background-color: var(--color-accent);
  color: var(--color-on-accent);
  font-weight: 600;
}

.quiz-generate__button--confirm:hover:not(:disabled) {
  background-color: var(--color-accent-hover);
}

.quiz-generate__button--confirm:disabled {
  cursor: not-allowed;
  opacity: 0.45;
}

@media (pointer: coarse) {
  .quiz-generate__button,
  .quiz-generate__choice {
    min-height: 44px;
  }
}
</style>
