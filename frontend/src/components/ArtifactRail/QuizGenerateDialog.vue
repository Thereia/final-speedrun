<script lang="ts">
/** 同页面可能同时开多个弹层，用模块级递增 id 保证 aria 关联不串（同 TextInputDialog） */
let dialogIdSeed = 0
</script>

<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import type { QuizDifficulty, QuizType } from '../../api/quizzes'
import {
  GENERATION_MAX_COUNT,
  GENERATION_MIN_COUNT,
  type GenerationOptions,
} from '../../stores/quizzes'

/**
 * 生成题目表单：只有「数量 / 难度 / 类型」三项。
 *
 * 类型没跟着数量一起省掉：后端 quiz_type 是必填，而且产物区同时展示课件题与试卷题，
 * 少了这一项就永远生成不出试卷题，那条展示路径等于死的。
 */
const props = defineProps<{ open: boolean; submitting: boolean }>()
const emit = defineEmits<{ confirm: [options: GenerationOptions]; cancel: [] }>()

interface Option<T> {
  value: T
  label: string
}

const DIFFICULTIES: Option<QuizDifficulty>[] = [
  { value: 'easy', label: '简单' },
  { value: 'medium', label: '中等' },
  { value: 'hard', label: '困难' },
]

const TYPES: Option<QuizType>[] = [
  { value: 'material_quiz', label: '课件题' },
  { value: 'past_exam_quiz', label: '试卷题' },
]

const DEFAULT_COUNT = 5

const uid = `quiz-generate-${++dialogIdSeed}`
const titleId = `${uid}-title`

const count = ref<number>(DEFAULT_COUNT)
const difficulty = ref<QuizDifficulty>('medium')
const quizType = ref<QuizType>('material_quiz')

/**
 * 输入框里可能是空串或超界值（用户正在打字），提交时再夹到区间，
 * 边打边纠正会让输入框自己跳数字。
 */
const normalizedCount = computed(() => {
  const value = Math.round(Number(count.value))
  if (!Number.isFinite(value)) {
    return DEFAULT_COUNT
  }
  return Math.min(GENERATION_MAX_COUNT, Math.max(GENERATION_MIN_COUNT, value))
})

function onConfirm(): void {
  if (props.submitting) {
    return
  }
  emit('confirm', {
    count: normalizedCount.value,
    difficulty: difficulty.value,
    quizType: quizType.value,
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
    quizType.value = 'material_quiz'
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
        <h2 :id="titleId" class="quiz-generate__title">生成题目</h2>
        <p class="quiz-generate__hint">按当前笔记本的资料出题，生成期间可以继续做别的事。</p>

        <label class="quiz-generate__label" :for="`${uid}-count`">数量（{{ GENERATION_MIN_COUNT }}–{{ GENERATION_MAX_COUNT }}）</label>
        <input
          :id="`${uid}-count`"
          v-model.number="count"
          class="quiz-generate__count"
          type="number"
          :min="GENERATION_MIN_COUNT"
          :max="GENERATION_MAX_COUNT"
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

        <span class="quiz-generate__label">类型</span>
        <div class="quiz-generate__row" role="group" aria-label="类型">
          <button
            v-for="option in TYPES"
            :key="option.value"
            type="button"
            class="quiz-generate__choice quiz-generate__type"
            :class="{ 'quiz-generate__choice--on': quizType === option.value }"
            :aria-pressed="quizType === option.value"
            @click="quizType = option.value"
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
