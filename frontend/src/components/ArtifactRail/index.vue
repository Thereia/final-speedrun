<script setup lang="ts">
/**
 * 左栏「产物」区：当前笔记本的题目集。
 *
 * 数据流：`useNotebooksStore().currentNotebookId` → `useQuizzesStore().load()` →
 * `GET /api/quizzes?notebook_id=` → 这里的列表；生成走 generate-job + 轮询，
 * 做题走 submit。视频脚本还没做，保留一条占位行，免得整块看起来「就这些了」。
 */
import { computed, onUnmounted, ref, watch } from 'vue'
import type { QuizItem } from '../../api/quizzes'
import { difficultyLabel, isChoiceQuiz, truncate, typeLabel } from '../../lib/quiz-labels'
import { useNotebooksStore } from '../../stores/notebooks'
import { useQuizzesStore, type GenerationOptions } from '../../stores/quizzes'
import QuizAnswerDialog from './QuizAnswerDialog.vue'
import QuizGenerateDialog from './QuizGenerateDialog.vue'

const notebooksStore = useNotebooksStore()
const quizzesStore = useQuizzesStore()

const notebookId = computed<string | null>(() => notebooksStore.currentNotebookId)

/** 生成表单开关 */
const generateOpen = ref(false)
/** 正在做的那道题；null 表示做题弹层没开 */
const activeQuiz = ref<QuizItem | null>(null)

const quizzes = computed(() => quizzesStore.quizzes)
const generation = computed(() => quizzesStore.generation)
const generationError = computed(() => quizzesStore.generationError)

const progressText = computed(() =>
  generation.value
    ? `${generation.value.progress.completed}/${generation.value.progress.total}`
    : '',
)

/** 进度条宽度：total 为 0 时给 0，别算出 NaN */
const progressPercent = computed(() => {
  const progress = generation.value?.progress
  if (!progress || progress.total <= 0) {
    return 0
  }
  return Math.min(100, Math.round((progress.completed / progress.total) * 100))
})

const generationStatusText = computed(() => {
  const status = generation.value?.status
  if (status === 'completed') {
    return '生成完成'
  }
  if (status === 'failed') {
    return '生成失败'
  }
  if (status === 'pending') {
    return '排队中'
  }
  return '生成中'
})

/** 没有笔记本时不可能出题：按钮置灰，别让用户点了才知道 */
const canGenerate = computed(() => Boolean(notebookId.value) && !quizzesStore.isStarting)

function reload(): void {
  if (notebookId.value) {
    void quizzesStore.load(notebookId.value)
  }
}

function openGenerate(): void {
  if (canGenerate.value) {
    generateOpen.value = true
  }
}

async function onGenerateConfirm(options: GenerationOptions): Promise<void> {
  const id = notebookId.value
  if (!id) {
    return
  }
  generateOpen.value = false
  await quizzesStore.startGeneration(id, options)
}

function closeGeneration(): void {
  quizzesStore.dismissGeneration()
}

function openQuiz(quiz: QuizItem): void {
  activeQuiz.value = quiz
}

function closeQuiz(): void {
  activeQuiz.value = null
}

/**
 * 切笔记本：停轮询、清掉上一本的题与任务，再拉新本的。
 * 不这么做的话，上一本的生成进度会挂在新笔记本名下，看着像新本在生成。
 */
watch(
  notebookId,
  (id) => {
    quizzesStore.reset()
    generateOpen.value = false
    activeQuiz.value = null
    if (id) {
      void quizzesStore.load(id)
    }
  },
  { immediate: true },
)

// 离开工作台（组件卸载）时别再轮询：任务在后端继续跑，前端刷新列表就能看到结果
onUnmounted(() => {
  quizzesStore.stopPolling()
})
</script>

<template>
  <section class="artifact-rail" aria-label="产物">
    <header class="artifact-rail__head">
      <h2 class="artifact-rail__title">产物</h2>
      <button
        type="button"
        class="artifact-rail__generate"
        :disabled="!canGenerate"
        @click="openGenerate"
      >
        生成题目
      </button>
    </header>

    <!-- 生成任务：进度、失败原因都留在这里，用户不用去猜后台在干什么 -->
    <div v-if="quizzesStore.isStarting" class="artifact-rail__job" role="status">
      <p class="artifact-rail__job-line">正在创建生成任务…</p>
    </div>
    <div v-else-if="generation" class="artifact-rail__job" role="status">
      <p class="artifact-rail__job-line">
        题目{{ generationStatusText }} · {{ progressText }}
        <span v-if="generation.progress.failed > 0" class="artifact-rail__job-failed">
          （失败 {{ generation.progress.failed }}）
        </span>
      </p>
      <div class="artifact-rail__bar" aria-hidden="true">
        <div class="artifact-rail__bar-fill" :style="{ width: `${progressPercent}%` }" />
      </div>
      <button type="button" class="artifact-rail__job-close" @click="closeGeneration">
        收起
      </button>
    </div>
    <!-- 任务级错误独立显示：轮询失败时进度块还在，错误不能被它挤掉 -->
    <p v-if="generationError" class="artifact-rail__error" role="alert">
      {{ generationError }}
      <button type="button" class="artifact-rail__link" @click="closeGeneration">关闭</button>
    </p>

    <p v-if="!notebookId" class="artifact-rail__note">先选一个笔记本，产物跟着笔记本走。</p>
    <p v-else-if="quizzesStore.isLoading" class="artifact-rail__note">题目加载中…</p>
    <p v-else-if="quizzesStore.listError" class="artifact-rail__error" role="alert">
      {{ quizzesStore.listError }}
      <button type="button" class="artifact-rail__link" @click="reload">重试</button>
    </p>
    <div v-else-if="quizzes.length === 0" class="artifact-rail__empty">
      <p class="artifact-rail__note">这个笔记本还没有题目。</p>
      <button type="button" class="artifact-rail__generate" :disabled="!canGenerate" @click="openGenerate">
        生成题目
      </button>
    </div>

    <ul class="artifact-rail__items">
      <li v-for="quiz in quizzes" :key="quiz.id" class="artifact-rail__row">
        <button type="button" class="artifact-rail__item" @click="openQuiz(quiz)">
          <span class="artifact-rail__icon artifact-rail__icon--q" aria-hidden="true">题</span>
          <span class="artifact-rail__body">
            <span class="artifact-rail__name-text">{{ truncate(quiz.question, 28) }}</span>
            <span class="artifact-rail__tags">
              <span class="artifact-rail__tag">{{ typeLabel(quiz.quiz_type) }}</span>
              <span class="artifact-rail__tag artifact-rail__tag--difficulty">
                {{ difficultyLabel(quiz.difficulty) }}
              </span>
              <span class="artifact-rail__meta">{{ isChoiceQuiz(quiz) ? '选择题' : '填空题' }}</span>
            </span>
          </span>
        </button>
      </li>

      <!-- 视频脚本没做：留一条明确的占位，别让人以为产物只有题目 -->
      <li class="artifact-rail__row">
        <span class="artifact-rail__item artifact-rail__item--locked" aria-disabled="true">
          <span class="artifact-rail__icon artifact-rail__icon--v" aria-hidden="true">视</span>
          <span class="artifact-rail__body">
            <span class="artifact-rail__name">
              <span class="artifact-rail__name-text">2PL 讲解 · 视频脚本</span>
              <span class="artifact-rail__tag">占位</span>
            </span>
            <span class="artifact-rail__meta">视频功能未做，点了没反应</span>
          </span>
        </span>
      </li>
    </ul>

    <QuizGenerateDialog
      :open="generateOpen"
      :submitting="quizzesStore.isStarting"
      @confirm="onGenerateConfirm"
      @cancel="generateOpen = false"
    />
    <QuizAnswerDialog
      v-if="activeQuiz && notebookId"
      :quiz="activeQuiz"
      :notebook-id="notebookId"
      @close="closeQuiz"
    />
  </section>
</template>

<style scoped>
.artifact-rail {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  min-height: 0;
  overflow: auto;
}

.artifact-rail__head {
  display: flex;
  flex: none;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 13px 14px 7px;
}

.artifact-rail__title {
  margin: 0;
  color: var(--color-text-muted);
  font-size: 11.5px;
  font-weight: 600;
  letter-spacing: 0.09em;
  text-transform: uppercase;
}

.artifact-rail__generate {
  flex: none;
  padding: 3px 9px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: transparent;
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
}

.artifact-rail__generate:hover:not(:disabled) {
  border-color: var(--color-accent);
  color: var(--color-text);
}

.artifact-rail__generate:disabled {
  cursor: not-allowed;
  opacity: 0.45;
}

.artifact-rail__note {
  margin: 0;
  padding: 0 14px 8px;
  color: var(--color-text-faint);
  font-size: var(--font-size-aux);
  line-height: 1.6;
}

.artifact-rail__empty {
  padding-bottom: 4px;
}

.artifact-rail__empty .artifact-rail__generate {
  margin: 0 14px 8px;
}

.artifact-rail__error {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 6px;
  margin: 0;
  padding: 0 14px 8px;
  color: var(--color-danger);
  font-size: var(--font-size-aux);
  line-height: 1.6;
}

/* 行内文字按钮：错误提示里的「重试 / 关闭」不该长成一块砖 */
.artifact-rail__link {
  padding: 0;
  border: 0;
  background: none;
  color: var(--color-link);
  font-size: var(--font-size-aux);
  text-decoration: underline;
}

.artifact-rail__job {
  margin: 0 10px 8px;
  padding: 8px 10px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: var(--color-surface-2);
}

.artifact-rail__job-line {
  margin: 0;
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
}

.artifact-rail__job-failed {
  color: var(--color-danger);
}

.artifact-rail__bar {
  height: 4px;
  margin: 6px 0;
  overflow: hidden;
  border-radius: 2px;
  background-color: var(--color-surface-3);
}

.artifact-rail__bar-fill {
  height: 100%;
  background-color: var(--color-accent);
  transition: width 0.3s ease;
}

.artifact-rail__job-close {
  padding: 0;
  border: 0;
  background: none;
  color: var(--color-text-faint);
  font-size: 11px;
}

.artifact-rail__job-close:hover {
  color: var(--color-text);
}

.artifact-rail__items {
  margin: 0;
  padding: 0 8px 8px;
  list-style: none;
}

.artifact-rail__row {
  display: block;
}

/* 真题目是按钮：可点、有 hover；占位行同一套排版但不给点击反馈 */
.artifact-rail__item {
  display: flex;
  gap: 9px;
  width: 100%;
  padding: 8px 10px;
  border: 0;
  border-radius: 8px;
  background: none;
  text-align: left;
}

button.artifact-rail__item {
  cursor: pointer;
}

button.artifact-rail__item:hover {
  background-color: var(--color-surface-2);
}

.artifact-rail__item--locked {
  cursor: default;
}

.artifact-rail__icon {
  display: grid;
  flex: 0 0 24px;
  width: 24px;
  height: 24px;
  margin-top: 1px;
  place-items: center;
  border-radius: 6px;
  font-size: 11px;
  font-weight: 700;
}

.artifact-rail__icon--q {
  background-color: var(--color-accent-soft);
  color: var(--color-link);
}

.artifact-rail__icon--v {
  background-color: var(--color-warning-soft);
  color: var(--color-warning);
}

.artifact-rail__body {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.artifact-rail__name {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.artifact-rail__name-text {
  overflow: hidden;
  color: var(--color-text);
  font-size: 12.5px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.artifact-rail__tags {
  display: flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
}

.artifact-rail__tag {
  flex: none;
  padding: 0 5px;
  border: 1px solid var(--color-border);
  border-radius: 4px;
  color: var(--color-text-muted);
  font-size: 11px;
  line-height: 1.55;
}

.artifact-rail__tag--difficulty {
  color: var(--color-warning);
}

.artifact-rail__meta {
  overflow: hidden;
  color: var(--color-text-faint);
  font-size: 11px;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
