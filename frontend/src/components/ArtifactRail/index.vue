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
import { fetchFileKnowledgePoints } from '../../api/files'
import type { FileKnowledgePoints } from '../../api/files'
import {
  cardActionsOf,
  cardKindOf,
  failureCountTextOf,
  failureTextOf,
  metaTextOf,
  progressTextOf,
  type QuizSetCardActions,
} from '../../lib/quiz-set-cards'
import {
  extractionProgressText,
  isExtractionInFlight,
} from '../../lib/file-knowledge-points'
import { examSplitText } from '../../lib/exam-import'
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
    // P2：试卷要先切题才出得了题。这时「已生成 0/5」看着像坏了，说出真相更好：
    // 「正在整理试卷（2/4）」。后端给进度（它知道有几页、切到哪页了）
    const split = examSplitText(set.exam_split)
    if (split) {
      return split
    }
    // Q2：别的都没变的时候，卡在「已生成 0/5」上看着像坏了。真相是第一次用这份
    // 资料出题要先整理知识点（几十秒），把这件事说出来比让用户猜强
    const extraction = extractionTextOf(set)
    return extraction ?? progressTextOf(set)
  }
  if (kind === 'failed') {
    return failureTextOf(set)
  }
  return metaTextOf(set)
}

/* ---------- Q2：现场整理知识点的进度 ---------- */

/**
 * 每套卡最近一次读到的「有没有文件正在现场整理知识点」。
 *
 * 为什么由卡片自己查：这是**文件**的进度，不是套卡的字段。套卡只知道自己有几份资料
 * （`source_file_ids`）与还在跑，要不要显示那句进度由资料侧的事实决定。加一个后端
 * 字段等于让套卡替文件转述，两处状态一漂移就会出现「卡片说在整理、详情页说整理好了」。
 */
const extractionBySet = ref<Record<string, { done: number; total: number }>>({})
/** 已经在查的套卡：每次列表轮询都重查会把请求放大成 N×轮询 */
const extractionLoading = new Set<string>()

async function refreshExtractionProgress(): Promise<void> {
  for (const set of sets.value) {
    if (cardKindOf(set) !== 'generating' || set.source_file_ids.length === 0) {
      if (extractionBySet.value[set.id]) {
        const next = { ...extractionBySet.value }
        delete next[set.id]
        extractionBySet.value = next
      }
      continue
    }
    if (extractionLoading.has(set.id)) {
      continue
    }
    extractionLoading.add(set.id)
    try {
      const views: FileKnowledgePoints[] = []
      for (const fileId of set.source_file_ids) {
        try {
          views.push(await fetchFileKnowledgePoints(set.notebook_id, fileId))
        } catch {
          // 单份查不到就当它没有进度，不打断整张卡
        }
      }
      const live = views.filter((view) => isExtractionInFlight(view))
      const next = { ...extractionBySet.value }
      if (live.length > 0) {
        // 多份同时在整理时取「总批数最多」的那份：用户关心的是这一轮还要多久
        const widest = live.reduce((best, view) =>
          view.batch_total > best.batch_total ? view : best,
        )
        next[set.id] = { done: widest.batch_done, total: widest.batch_total }
      } else {
        delete next[set.id]
      }
      extractionBySet.value = next
    } finally {
      extractionLoading.delete(set.id)
    }
  }
}

/** 这张卡要不要显示「正在整理这份资料的知识点（1/3）」 */
function extractionTextOf(set: QuizSet): string | null {
  const progress = extractionBySet.value[set.id]
  if (!progress) {
    return null
  }
  return extractionProgressText(progress.done, progress.total)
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

// 每次列表轮询刷完顺手看一眼「有没有资料在整理知识点」。搭在已有的 2 秒节拍上，
// 不再起第二个定时器：两个定时器迟早会各停各的
watch(sets, () => void refreshExtractionProgress(), { immediate: true })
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
