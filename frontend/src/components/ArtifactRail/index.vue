<script setup lang="ts">
/**
 * 左栏「产物」区：只渲染试题集（套卡），不再有散题列表与独立的生成进度块。
 *
 * 数据流：`useNotebooksStore().currentNotebookId` → `useQuizSetsStore().load()` →
 * `GET /api/quiz-sets?notebook_id=` → 四类卡片（§5.1）。生成走 `POST /api/quiz-sets`，
 * 响应里的实体直接变一张灰卡，不等列表刷新。视频脚本还没做，保留一条占位行。
 */
import { computed, onUnmounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import type { CreateQuizSetOptions, QuizSet } from '../../api/quiz-sets'
import {
  cardActionsOf,
  cardKindOf,
  failureCountTextOf,
  failureTextOf,
  metaTextOf,
  progressTextOf,
  type QuizSetCardActions,
} from '../../lib/quiz-set-cards'
import { useNotebooksStore } from '../../stores/notebooks'
import { useQuizSetsStore } from '../../stores/quizSets'
import ConfirmDialog from '../ui/ConfirmDialog.vue'
import TextInputDialog from '../ui/TextInputDialog.vue'
import QuizGenerateDialog from './QuizGenerateDialog.vue'

const notebooksStore = useNotebooksStore()
const quizSetsStore = useQuizSetsStore()
// 单测里不装路由时是 undefined：导航属于增强，不该让整块产物区挂掉
const router = useRouter()

const notebookId = computed<string | null>(() => notebooksStore.currentNotebookId)
const sets = computed(() => quizSetsStore.sets)

/** 生成表单开关 */
const generateOpen = ref(false)
/** 正在改名的套卡；null 表示弹层没开 */
const renameTarget = ref<QuizSet | null>(null)
/** 正在确认删除的套卡；null 表示弹层没开 */
const deleteTarget = ref<QuizSet | null>(null)

/** 没有笔记本时不可能出题：按钮置灰，别让用户点了才知道 */
const canGenerate = computed(() => Boolean(notebookId.value) && !quizSetsStore.isStarting)

/** 首屏加载才显示「加载中」；轮询刷新时卡片原地更新，不闪骨架 */
const showLoading = computed(() => quizSetsStore.isLoading && sets.value.length === 0)

function reload(): void {
  if (notebookId.value) {
    void quizSetsStore.load(notebookId.value)
  }
}

function openGenerate(): void {
  if (canGenerate.value) {
    generateOpen.value = true
  }
}

function onGenerateConfirm(options: CreateQuizSetOptions): void {
  const id = notebookId.value
  if (!id) {
    return
  }
  generateOpen.value = false
  void quizSetsStore.startGeneration(id, options)
}

function openSet(set: QuizSet): void {
  void router?.push(`/quiz-sets/${set.id}`)
}

/* ---------- 卡片动作：按钮集合来自 §3 的表（lib/quiz-set-cards.ts） ---------- */

/** 这一张卡有没有任何可点的动作：决定「动作行」是否渲染 */
function hasActions(actions: QuizSetCardActions): boolean {
  return Object.values(actions).some(Boolean)
}

function startRename(set: QuizSet): void {
  renameTarget.value = set
}

function onRenameConfirm(title: string): void {
  const target = renameTarget.value
  renameTarget.value = null
  if (target) {
    void quizSetsStore.rename(target.id, title)
  }
}

function startDelete(set: QuizSet): void {
  deleteTarget.value = set
}

function onDeleteConfirm(): void {
  const target = deleteTarget.value
  deleteTarget.value = null
  if (target) {
    void quizSetsStore.remove(target.id)
  }
}

/** 「补全」与「重试」打同一个端点：§4 只有 fill-failures 这一个动作，区别只在文案 */
function onFillFailures(set: QuizSet): void {
  void quizSetsStore.fillFailures(set.id)
}

function onDuplicate(set: QuizSet): void {
  void quizSetsStore.duplicate(set.id)
}

/* ---------- 卡片文案 ---------- */

/** 灰卡不给标题：套卡还没有标题（后端完成后才写），占位文案统一 */
function titleOf(set: QuizSet): string {
  if (cardKindOf(set) === 'generating') {
    return '正在生成…'
  }
  return set.title.trim() || '未命名试题集'
}

function iconOf(set: QuizSet): string {
  const kind = cardKindOf(set)
  if (kind === 'generating') {
    return '生'
  }
  return kind === 'failed' ? '断' : '题'
}

function metaOf(set: QuizSet): string {
  const kind = cardKindOf(set)
  if (kind === 'generating') {
    return progressTextOf(set)
  }
  if (kind === 'failed') {
    return failureTextOf(set)
  }
  return metaTextOf(set)
}

/**
 * 切笔记本：停轮询、清掉上一本的套卡，再拉新本的。
 * 不这么做的话，上一本的灰卡会挂在新笔记本名下，看着像新本在生成。
 */
watch(
  notebookId,
  (id) => {
    quizSetsStore.reset()
    generateOpen.value = false
    renameTarget.value = null
    deleteTarget.value = null
    if (id) {
      void quizSetsStore.load(id)
    }
  },
  { immediate: true },
)

// 离开工作台（组件卸载）时别再轮询：生成在后端继续跑，回来刷新列表就能看到结果
onUnmounted(() => {
  quizSetsStore.stopPolling()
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

    <!-- 卡片动作失败的提示：改名 / 重练 / 补全 / 删除 / 生成都往这里报原因 -->
    <p v-if="quizSetsStore.actionError" class="artifact-rail__error" role="alert">
      {{ quizSetsStore.actionError }}
      <button type="button" class="artifact-rail__link" @click="quizSetsStore.dismissActionError()">
        关闭
      </button>
    </p>

    <p v-if="!notebookId" class="artifact-rail__note">先选一个笔记本，产物跟着笔记本走。</p>
    <p v-else-if="showLoading" class="artifact-rail__note">试题集加载中…</p>
    <p v-else-if="quizSetsStore.listError" class="artifact-rail__error" role="alert">
      {{ quizSetsStore.listError }}
      <button type="button" class="artifact-rail__link" @click="reload">重试</button>
    </p>
    <div v-else-if="sets.length === 0" class="artifact-rail__empty">
      <p class="artifact-rail__note">这个笔记本还没有试题集。</p>
      <button
        type="button"
        class="artifact-rail__generate"
        :disabled="!canGenerate"
        @click="openGenerate"
      >
        生成题目
      </button>
    </div>

    <ul class="artifact-rail__items">
      <li v-for="set in sets" :key="set.id" class="artifact-rail__row">
        <!-- 四类卡片共用一套排版，靠 --generating / --completed / --partial / --failed 分色 -->
        <div
          class="artifact-rail__card"
          :class="`artifact-rail__card--${cardKindOf(set)}`"
          :data-set-id="set.id"
        >
          <button
            type="button"
            class="artifact-rail__item"
            :class="{ 'artifact-rail__item--locked': !cardActionsOf(set).open }"
            :disabled="!cardActionsOf(set).open"
            data-action="open"
            @click="openSet(set)"
          >
            <span
              class="artifact-rail__icon"
              :class="`artifact-rail__icon--${cardKindOf(set)}`"
              aria-hidden="true"
            >
              {{ iconOf(set) }}
            </span>
            <span class="artifact-rail__body">
              <span class="artifact-rail__name">
                <span class="artifact-rail__name-text">{{ titleOf(set) }}</span>
                <span v-if="cardKindOf(set) === 'generating'" class="artifact-rail__tag">生成中</span>
              </span>
              <span class="artifact-rail__meta">
                <span class="artifact-rail__meta-text">{{ metaOf(set) }}</span>
                <span
                  v-if="cardKindOf(set) === 'partial'"
                  class="artifact-rail__failed-count"
                >
                  {{ failureCountTextOf(set) }}
                </span>
              </span>
            </span>
          </button>

          <div v-if="hasActions(cardActionsOf(set))" class="artifact-rail__actions">
            <button
              v-if="cardActionsOf(set).fill"
              type="button"
              class="artifact-rail__act"
              data-action="fill"
              :disabled="quizSetsStore.busySetId !== null"
              @click="onFillFailures(set)"
            >
              补全
            </button>
            <button
              v-if="cardActionsOf(set).retry"
              type="button"
              class="artifact-rail__act"
              data-action="retry"
              :disabled="quizSetsStore.busySetId !== null"
              @click="onFillFailures(set)"
            >
              重试
            </button>
            <button
              v-if="cardActionsOf(set).rename"
              type="button"
              class="artifact-rail__act"
              data-action="rename"
              :disabled="quizSetsStore.busySetId !== null"
              @click="startRename(set)"
            >
              改名
            </button>
            <button
              v-if="cardActionsOf(set).duplicate"
              type="button"
              class="artifact-rail__act"
              data-action="duplicate"
              :disabled="quizSetsStore.busySetId !== null"
              @click="onDuplicate(set)"
            >
              重练
            </button>
            <button
              v-if="cardActionsOf(set).remove"
              type="button"
              class="artifact-rail__act artifact-rail__act--danger"
              data-action="remove"
              :disabled="quizSetsStore.busySetId !== null"
              @click="startDelete(set)"
            >
              删除
            </button>
          </div>
        </div>
      </li>

      <!-- 视频脚本没做：留一条明确的占位，别让人以为产物只有试题集 -->
      <li class="artifact-rail__row">
        <span
          class="artifact-rail__item artifact-rail__item--locked"
          data-artifact="video"
          aria-disabled="true"
        >
          <span class="artifact-rail__icon artifact-rail__icon--video" aria-hidden="true">视</span>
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
      :submitting="quizSetsStore.isStarting"
      :files="notebooksStore.files"
      @confirm="onGenerateConfirm"
      @cancel="generateOpen = false"
    />
    <TextInputDialog
      :open="renameTarget !== null"
      title="改试题集标题"
      label="标题"
      :initial="renameTarget?.title ?? ''"
      @confirm="onRenameConfirm"
      @cancel="renameTarget = null"
    />
    <ConfirmDialog
      :open="deleteTarget !== null"
      title="删除试题集"
      :message="`删除「${deleteTarget?.title || '未命名试题集'}」？这套的题目与做题记录会一起删掉。`"
      @confirm="onDeleteConfirm"
      @cancel="deleteTarget = null"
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

.artifact-rail__items {
  margin: 0;
  padding: 0 8px 8px;
  list-style: none;
}

.artifact-rail__row {
  display: block;
}

.artifact-rail__card {
  border: 1px solid transparent;
  border-radius: 8px;
}

/* 灰卡：生成中的套卡不吸引点击，底色压暗一档 */
.artifact-rail__card--generating {
  background-color: var(--color-surface-2);
}

.artifact-rail__card--partial {
  border-color: var(--color-danger-border);
}

.artifact-rail__card--failed {
  border-color: var(--color-border);
  background-color: var(--color-surface-2);
}

/* 真套卡的主行是按钮：可点、有 hover；占位行与灰卡同一套排版但不给点击反馈 */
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

button.artifact-rail__item:hover:enabled {
  background-color: var(--color-surface-2);
}

.artifact-rail__item--locked {
  cursor: default;
}

button.artifact-rail__item:disabled {
  cursor: default;
  opacity: 1;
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

.artifact-rail__icon--completed,
.artifact-rail__icon--partial {
  background-color: var(--color-accent-soft);
  color: var(--color-link);
}

.artifact-rail__icon--generating {
  background-color: var(--color-surface-3);
  color: var(--color-text-muted);
}

.artifact-rail__icon--failed {
  background-color: var(--color-danger-soft);
  color: var(--color-danger);
}

.artifact-rail__icon--video {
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

.artifact-rail__meta {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 6px;
  min-width: 0;
  color: var(--color-text-faint);
  font-size: 11px;
}

.artifact-rail__meta-text {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 失败原因 / 部分失败计数用红字：这两处是用户要判断「要不要补」的唯一线索 */
.artifact-rail__card--failed .artifact-rail__meta-text,
.artifact-rail__failed-count {
  color: var(--color-danger);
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

.artifact-rail__actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  padding: 0 10px 8px 43px;
}

.artifact-rail__act {
  padding: 1px 8px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: transparent;
  color: var(--color-text-muted);
  font-size: 11px;
}

.artifact-rail__act:hover:not(:disabled) {
  border-color: var(--color-accent);
  color: var(--color-text);
}

.artifact-rail__act:disabled {
  cursor: not-allowed;
  opacity: 0.45;
}

.artifact-rail__act--danger:hover:not(:disabled) {
  border-color: var(--color-danger-border);
  color: var(--color-danger);
}
</style>
