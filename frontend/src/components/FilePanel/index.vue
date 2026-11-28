<script setup lang="ts">
import { computed, onUnmounted, ref } from 'vue'
import ConfirmDialog from '../ui/ConfirmDialog.vue'
import { useFilesStore } from '../../stores/files'
import type { UploadTask } from '../../stores/files'
import { useNotebooksStore } from '../../stores/notebooks'
import type { NotebookFile } from '../../api/notebooks'
import { fetchFileKnowledgePoints } from '../../api/files'
import type { FileKnowledgePoints } from '../../api/files'
import {
  inFlightTextOf,
  isExtractionInFlight,
  pointMetaText,
  pointsStatusText,
  pointsTitle,
  shouldShowPoints,
  truncatedText,
} from '../../lib/file-knowledge-points'
import {
  examImportText,
  examPendingText,
  examUnclassifiedText,
  referenceQuestionsText,
} from '../../lib/exam-import'

const props = defineProps<{ notebookId: string }>()

/** 全部成功的队列停一会儿再收起：够看清，又不至于一直挂在面板上 */
const QUEUE_HIDE_DELAY_MS = 6000

const filesStore = useFilesStore()
const notebooksStore = useNotebooksStore()

const fileInputRef = ref<HTMLInputElement | null>(null)
/** 本次上传的用途：课件进向量检索，试卷只存原文 */
const uploadCategory = ref<'material' | 'exam'>('material')
const uploadMenu = ref(false)
/** 等待二次确认的文件；null 表示确认弹层没打开 */
const pendingDelete = ref<NotebookFile | null>(null)
let queueTimer: ReturnType<typeof setTimeout> | null = null

const files = computed(() => filesStore.files)
const materialFiles = computed(() => files.value.filter((file) => file.category !== 'exam'))
const examFiles = computed(() => files.value.filter((file) => file.category === 'exam'))
const uploadCurrent = computed(() => filesStore.uploadCurrent)
const deleteMessage = computed(() =>
  pendingDelete.value ? `从笔记本移除「${pendingDelete.value.title}」吗？` : '',
)

interface FileGroup {
  key: 'material' | 'exam'
  title: string
  badge: string
  badgeClass: string
  empty: string
  files: NotebookFile[]
}

/**
 * 两组行现在完全同构（勾选框 + 文件名 + 移除），只是分组标题与徽标不同；
 * 行本身不再显示切片数 / 页数这类用户不关心的元信息。
 */
const groups = computed<FileGroup[]>(() => [
  {
    key: 'material',
    title: '课件',
    badge: '向量检索',
    badgeClass: 'file-panel__badge--v',
    empty: '还没有课件，点右上角「上传」放课件。',
    files: materialFiles.value,
  },
  {
    key: 'exam',
    title: '试卷 / 作业',
    badge: '按页读取',
    badgeClass: 'file-panel__badge--p',
    empty: '还没有试卷 / 作业，点右上角「上传」放试卷。',
    files: examFiles.value,
  },
])

function clearQueueTimer(): void {
  if (queueTimer !== null) {
    clearTimeout(queueTimer)
    queueTimer = null
  }
}

/**
 * 队列什么时候收起：有失败就一直留着（用户要读原因），全成功才延时清空。
 */
function scheduleQueueHide(): void {
  clearQueueTimer()
  if (filesStore.uploadTasks.length === 0) {
    return
  }
  const hasFailure = filesStore.uploadTasks.some((task) => task.status === 'failed')
  if (hasFailure) {
    return
  }
  queueTimer = setTimeout(() => {
    filesStore.clearUploadTasks()
    queueTimer = null
  }, QUEUE_HIDE_DELAY_MS)
}

onUnmounted(clearQueueTimer)

function openFilePicker(): void {
  fileInputRef.value?.click()
}

/** 上传菜单里选一类：定了用途再打开文件选择框 */
function chooseUpload(category: 'material' | 'exam'): void {
  uploadCategory.value = category
  uploadMenu.value = false
  openFilePicker()
}

/** 选中的文件按顺序逐个上传（串行，见 files store 的 uploadMany） */
async function handleFiles(list: FileList | null | undefined): Promise<void> {
  const selected = list ? Array.from(list) : []
  if (selected.length === 0) {
    return
  }
  clearQueueTimer()
  await filesStore.uploadMany(props.notebookId, selected, uploadCategory.value)
  scheduleQueueHide()
}

function onFileChange(event: Event): void {
  const input = event.target as HTMLInputElement
  void handleFiles(input.files)
  // 允许重复选择同一个文件
  input.value = ''
}

/** 停用只影响本笔记本检索，不删文件——所以用开关而不是删除 */
async function onToggle(file: NotebookFile, enabled: boolean): Promise<void> {
  await filesStore.toggleEnabled(props.notebookId, file.file_id, enabled)
}

function onDelete(file: NotebookFile): void {
  if (filesStore.deletingFileId) {
    return
  }
  pendingDelete.value = file
}

async function onDeleteConfirm(): Promise<void> {
  const file = pendingDelete.value
  pendingDelete.value = null
  if (!file) {
    return
  }
  await filesStore.remove(props.notebookId, file.file_id)
}

/** 失败行要能一眼看到原因，失败文案已经在 store 里组装好 */
function taskRole(task: UploadTask): 'alert' | undefined {
  return task.status === 'failed' ? 'alert' : undefined
}

/* ---------- 文件级知识点（Q2）：折叠区，展开时才拉一次 ---------- */

/**
 * 每个文件的三态：`undefined` 没拉过、`'loading'` 拉取中、对象是结果、`'error'` 失败。
 *
 * 为什么要缓存：折叠区一开一关就是一次请求，而清单不会在用户看的时候变。只在
 * **展开那一刻**拉一次，失败后重开折叠区会重试（这是用户唯一的补救手段）。
 */
const pointsById = ref<Record<string, FileKnowledgePoints | 'loading' | 'error'>>({})

function pointsOf(file: NotebookFile): FileKnowledgePoints | null {
  const entry = pointsById.value[file.file_id]
  return entry && entry !== 'loading' && entry !== 'error' ? entry : null
}

function pointsLoading(file: NotebookFile): boolean {
  return pointsById.value[file.file_id] === 'loading'
}

function pointsFailed(file: NotebookFile): boolean {
  return pointsById.value[file.file_id] === 'error'
}

async function loadPoints(file: NotebookFile): Promise<void> {
  // 已经拿到就不再请求：`<details>` 的 toggle 会重复触发
  if (pointsOf(file)) {
    return
  }
  pointsById.value = { ...pointsById.value, [file.file_id]: 'loading' }
  try {
    const view = await fetchFileKnowledgePoints(props.notebookId, file.file_id)
    pointsById.value = { ...pointsById.value, [file.file_id]: view }
  } catch {
    // 取不到不能挡住资料面板：这一块本来只是「顺便看看」
    pointsById.value = { ...pointsById.value, [file.file_id]: 'error' }
  }
}

/** 试卷不切块、也没有文件级清单，折叠区只给课件 */
async function onTogglePoints(file: NotebookFile, open: boolean): Promise<void> {
  if (open) {
    await loadPoints(file)
  }
}

/* ---------- 试卷的导入结果（P2 §7）：一行说清这卷怎么变成题的 ---------- */

/**
 * 这一行给什么：按题导入 / 按页导入 / 「下次出题时整理」。
 *
 * 判定全在 `lib/exam-import.ts`（三处共用那一份），这里只按顺序挑第一条能说的。
 * 都说不出来（课件）就什么都不渲染，不摆一个空行。
 */
function examLineOf(file: NotebookFile): string | null {
  return examImportText(file) ?? examPendingText(file)
}

/** 未归类比例高那一行（§5.3）：只说结论，不重复后端那句告警的措辞 */
function examWarningOf(file: NotebookFile): string | null {
  return examUnclassifiedText(file)
}
</script>

<template>
  <section class="file-panel" aria-label="资料">
    <header class="file-panel__head">
      <h2 class="file-panel__title">资料</h2>
      <span class="file-panel__count">{{ files.length }}</span>
      <div class="file-panel__upload-wrap">
        <button type="button" class="file-panel__upload" @click="uploadMenu = !uploadMenu">
          上传
        </button>
        <template v-if="uploadMenu">
          <div class="file-panel__backdrop" @click="uploadMenu = false" />
          <div class="file-panel__menu">
            <button type="button" class="file-panel__menu-item" @click="chooseUpload('material')">
              <span>上传课件</span>
              <small>PDF / DOCX / MD / TXT · 切块并向量化，参与检索</small>
            </button>
            <button type="button" class="file-panel__menu-item" @click="chooseUpload('exam')">
              <span>上传试卷 / 作业</span>
              <small>PDF 按页存原文 · 不向量化，按名按页读取</small>
            </button>
            <p class="file-panel__menu-note">PPT 请先导出 PDF</p>
          </div>
        </template>
      </div>
      <input
        ref="fileInputRef"
        class="file-panel__input"
        type="file"
        accept=".pdf,.docx,.md,.markdown,.txt"
        multiple
        @change="onFileChange"
      />
    </header>

    <p v-if="uploadCurrent" class="file-panel__uploading" role="status">
      正在上传 {{ uploadCurrent.index }}/{{ uploadCurrent.total }}：{{ uploadCurrent.name }}
    </p>

    <ul v-if="filesStore.uploadTasks.length > 0" class="file-panel__queue">
      <li
        v-for="task in filesStore.uploadTasks"
        :key="task.id"
        class="file-panel__queue-item"
        :class="`file-panel__queue-item--${task.status}`"
        :role="taskRole(task)"
      >
        <span class="file-panel__queue-name" :title="task.name">{{ task.name }}</span>
        <span class="file-panel__queue-message">{{ task.message }}</span>
      </li>
    </ul>

    <p v-if="filesStore.errorMessage" class="file-panel__feedback" role="alert">
      {{ filesStore.errorMessage }}
    </p>

    <div class="file-panel__files">
      <p v-if="notebooksStore.isLoadingDetail && files.length === 0" class="file-panel__status">
        加载中…
      </p>

      <template v-else>
        <template v-for="group in groups" :key="group.key">
          <div
            class="file-panel__group"
            :class="{ 'file-panel__group--gap': group.key === 'exam' }"
          >
            <span>{{ group.title }}</span>
            <span class="file-panel__badge" :class="group.badgeClass">{{ group.badge }}</span>
          </div>
          <p v-if="group.files.length === 0" class="file-panel__empty">{{ group.empty }}</p>
          <div
            v-for="file in group.files"
            :key="file.file_id"
            class="file-panel__entry"
            :data-file-id="file.file_id"
          >
            <div class="file-panel__row">
              <label class="file-panel__check">
                <input
                  type="checkbox"
                  :checked="file.is_enabled !== false"
                  :disabled="filesStore.togglingFileId !== null"
                  :aria-label="`${file.is_enabled === false ? '启用' : '停用'}文件 ${file.title}`"
                  @change="onToggle(file, ($event.target as HTMLInputElement).checked)"
                />
                <span class="file-panel__box" aria-hidden="true" />
              </label>
              <span class="file-panel__name" :title="file.title">{{ file.title }}</span>
              <button
                type="button"
                class="file-panel__remove"
                :disabled="filesStore.deletingFileId !== null"
                @click="onDelete(file)"
              >
                移除
              </button>
            </div>

            <!-- 试卷的导入结果（P2）：已按题导入 N 题 / 按页导入，共 N 页 / 下次出题时整理 -->
            <p v-if="examLineOf(file)" class="file-panel__exam-line">
              {{ examLineOf(file) }}
            </p>
            <p v-if="examWarningOf(file)" class="file-panel__exam-warn">
              {{ examWarningOf(file) }}
            </p>

            <!-- 这份资料的知识点（Q2）：默认收起，展开才拉一次；扫描件/没提炼过各有各的话 -->
            <details
              v-if="group.key === 'material'"
              class="file-panel__points"
              @toggle="onTogglePoints(file, ($event.target as HTMLDetailsElement).open)"
            >
              <summary class="file-panel__points-summary">
                <!-- 没有清单时不带条数：`知识点（0）` 会被读成「整理过了，只是没有」 -->
                {{
                  pointsOf(file) && shouldShowPoints(pointsOf(file))
                    ? pointsTitle(pointsOf(file)!)
                    : '这份资料的知识点'
                }}
              </summary>

              <p v-if="pointsLoading(file)" class="file-panel__points-note">加载中…</p>
              <p v-else-if="pointsFailed(file)" class="file-panel__points-note">
                取不到这份资料的知识点，稍后再试
              </p>
              <template v-else-if="pointsOf(file)">
                <p
                  v-if="shouldShowPoints(pointsOf(file)) && isExtractionInFlight(pointsOf(file))"
                  class="file-panel__points-progress file-panel__points-progress--live"
                >
                  {{ inFlightTextOf(pointsOf(file)!) }}
                </p>
                <!-- 在途时不叠「上次没成功」那句：同一件事说两遍，用户会以为坏了两次 -->
                <p
                  v-if="!isExtractionInFlight(pointsOf(file)) && pointsStatusText(pointsOf(file)!)"
                  class="file-panel__points-note"
                >
                  {{ pointsStatusText(pointsOf(file)!) }}
                </p>
                <p v-if="truncatedText(pointsOf(file)!)" class="file-panel__points-note">
                  {{ truncatedText(pointsOf(file)!) }}
                </p>
                <ul v-if="pointsOf(file)!.points.length > 0" class="file-panel__points-list">
                  <li
                    v-for="(point, index) in pointsOf(file)!.points"
                    :key="`${point.point}-${index}`"
                    class="file-panel__points-item"
                  >
                    <span class="file-panel__points-text">{{ point.point }}</span>
                    <span v-if="pointMetaText(point)" class="file-panel__points-meta">
                      {{ pointMetaText(point) }}
                    </span>
                    <!-- 参考题（S5）：这个点以前考过的真题。只读，不参与出题 -->
                    <span
                      v-if="referenceQuestionsText(point.reference_questions)"
                      class="file-panel__points-references"
                    >
                      {{ referenceQuestionsText(point.reference_questions) }}
                    </span>
                  </li>
                </ul>
                <p v-if="!shouldShowPoints(pointsOf(file))" class="file-panel__points-note">
                  这份资料还没有整理过知识点，第一次用它出题时会整理。
                </p>
              </template>
            </details>
          </div>
        </template>
      </template>
    </div>

    <p class="file-panel__note">
      课件参与向量检索与出题；试卷不切块，切成题之后只作为知识点的参考题。
    </p>

    <ConfirmDialog
      :open="pendingDelete !== null"
      title="移除文件"
      :message="deleteMessage"
      confirm-text="移除"
      @confirm="onDeleteConfirm"
      @cancel="pendingDelete = null"
    />
  </section>
</template>

<style scoped>
.file-panel {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-height: 0;
  overflow: hidden;
}

.file-panel__head {
  display: flex;
  flex: none;
  align-items: center;
  gap: 8px;
  padding: 11px 14px 7px;
}

.file-panel__title {
  margin: 0;
  color: var(--color-text-faint);
  font-size: 11.5px;
  font-weight: 600;
  letter-spacing: 0.09em;
  text-transform: uppercase;
}

.file-panel__count {
  color: var(--color-text-faint);
  font-size: 11px;
}

.file-panel__upload-wrap {
  position: relative;
  margin-left: auto;
}

.file-panel__upload {
  padding: 4px 9px;
  border: 1px solid var(--color-accent-soft);
  border-radius: 7px;
  background-color: var(--color-accent-soft);
  color: var(--color-link);
  font-size: 12.5px;
}

.file-panel__backdrop {
  position: fixed;
  inset: 0;
  z-index: 20;
}

.file-panel__menu {
  position: absolute;
  top: calc(100% + 6px);
  right: 0;
  z-index: 30;
  min-width: 280px;
  padding: 6px;
  border: 1px solid var(--color-border);
  border-radius: 10px;
  background-color: var(--color-surface);
  box-shadow: var(--shadow-pop);
}

.file-panel__menu-item {
  display: flex;
  flex-direction: column;
  gap: 1px;
  width: 100%;
  padding: 7px 9px;
  border: 0;
  border-radius: 7px;
  background: none;
  text-align: left;
}

.file-panel__menu-item:hover {
  background-color: var(--color-surface-2);
}

.file-panel__menu-item small,
.file-panel__menu-note {
  color: var(--color-text-muted);
  font-size: 11.5px;
}

.file-panel__menu-note {
  margin: 4px 0 0;
  padding: 0 9px 4px;
}

.file-panel__input {
  display: none;
}

.file-panel__uploading {
  margin: 0;
  padding: 0 14px 6px;
  color: var(--color-text-muted);
  font-size: 11.5px;
}

.file-panel__queue {
  margin: 0;
  padding: 0 12px 6px;
  list-style: none;
}

.file-panel__queue-item {
  display: flex;
  gap: 8px;
  padding: 2px 0;
  color: var(--color-text-muted);
  font-size: 11.5px;
}

.file-panel__queue-name {
  max-width: 55%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.file-panel__queue-item--failed {
  color: var(--color-danger);
}

.file-panel__feedback {
  margin: 0;
  padding: 0 14px 6px;
  color: var(--color-danger);
  font-size: 11.5px;
}

.file-panel__files {
  flex: 1 1 auto;
  min-height: 0;
  padding: 0 8px 8px;
  overflow: auto;
}

.file-panel__status {
  margin: 0;
  padding: 8px 6px;
  color: var(--color-text-muted);
  font-size: 11.5px;
}

.file-panel__group {
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 7px 8px 3px;
  color: var(--color-text-faint);
  font-size: 10.5px;
  letter-spacing: 0.06em;
}

.file-panel__group--gap {
  margin-top: 2px;
}

/* 空分组也留标题，只把内容换成一句空态：两组各自知道自己缺什么 */
.file-panel__empty {
  margin: 0;
  padding: 3px 8px 8px;
  color: var(--color-text-muted);
  font-size: 11.5px;
  line-height: 1.5;
}

.file-panel__badge {
  padding: 0 5px;
  border: 1px solid var(--color-border);
  border-radius: 4px;
  font-size: 10px;
  letter-spacing: 0;
}

.file-panel__badge--v {
  border-color: var(--color-accent-soft);
  background-color: var(--color-accent-soft);
  color: var(--color-link);
}

.file-panel__badge--p {
  border-color: var(--color-warning-soft);
  background-color: var(--color-warning-soft);
  color: var(--color-warning);
}

.file-panel__row {
  position: relative;
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 6px 8px;
  border-radius: 7px;
  font-size: 12.5px;
}

.file-panel__row:hover {
  background-color: var(--color-surface-2);
}

/* 折叠区（Q2）：与上面的行同一左边界，展开后它属于这一份资料 */
.file-panel__entry {
  display: block;
}

/* 试卷的导入结果：小字、与行同一左边界，不抢文件名的地方 */
.file-panel__exam-line {
  margin: -2px 8px 4px 40px;
  color: var(--color-text-faint);
  font-size: 11.5px;
  line-height: 1.6;
}

/* 未归类比例高：这一条是提醒不是错误，用警告色但不用红色 */
.file-panel__exam-warn {
  margin: 0 8px 4px 40px;
  color: var(--color-warning);
  font-size: 11.5px;
  line-height: 1.6;
}

.file-panel__points {
  margin: 0 8px 4px 40px;
  color: var(--color-text-faint);
  font-size: 11.5px;
}

.file-panel__points-summary {
  cursor: pointer;
  color: var(--color-text-muted);
  line-height: 1.9;
  list-style: none;
}

.file-panel__points-summary::-webkit-details-marker {
  display: none;
}

.file-panel__points-summary::before {
  content: '›';
  display: inline-block;
  width: 10px;
  color: var(--color-text-faint);
}

.file-panel__points[open] .file-panel__points-summary::before {
  content: '⌄';
}

.file-panel__points-note {
  margin: 0 0 3px 10px;
  color: var(--color-text-faint);
  line-height: 1.6;
}

/* 在途进度：与「说明」区分开，它是在动的东西，不是结论 */
.file-panel__points-progress {
  margin: 0 0 3px 10px;
  color: var(--color-text-muted);
}

.file-panel__points-progress--live {
  color: var(--color-link);
}

.file-panel__points-list {
  margin: 2px 0 6px 10px;
  padding: 0;
  list-style: none;
}

.file-panel__points-item {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 6px;
  padding: 2px 0;
  line-height: 1.6;
}

.file-panel__points-text {
  color: var(--color-text);
}

.file-panel__points-meta {
  color: var(--color-text-faint);
  font-size: 11px;
}

/* 参考题：比章节/页码再弱一档——它是「以前考过」，不是这份资料的属性 */
.file-panel__points-references {
  flex-basis: 100%;
  padding-left: 10px;
  color: var(--color-text-faint);
  font-size: 11px;
  line-height: 1.5;
}

.file-panel__check {
  position: relative;
  display: flex;
  flex: none;
  cursor: pointer;
}

.file-panel__check input {
  position: absolute;
  width: 14px;
  height: 14px;
  opacity: 0;
}

.file-panel__box {
  display: grid;
  place-items: center;
  width: 14px;
  height: 14px;
  border: 1px solid var(--color-border);
  border-radius: 4px;
}

.file-panel__check input:checked + .file-panel__box {
  border-color: var(--color-accent);
  background-color: var(--color-accent);
}

/* 原生 input 是透明的，焦点环要画在可见方框上，否则键盘操作看不到焦点 */
.file-panel__check input:focus-visible + .file-panel__box {
  outline: 2px solid var(--color-accent);
  outline-offset: 1px;
}

.file-panel__check input:checked + .file-panel__box::after {
  display: block;
  width: 7px;
  height: 4px;
  border-bottom: 2px solid var(--color-on-accent);
  border-left: 2px solid var(--color-on-accent);
  content: '';
  transform: rotate(-45deg) translateY(-1px);
}

.file-panel__name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  color: var(--color-text);
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 移除是覆盖式按钮：不占常驻宽度，悬停时盖在文件名右侧 */
.file-panel__remove {
  position: absolute;
  top: 50%;
  right: 8px;
  padding: 0 2px;
  border: 0;
  background: none;
  color: var(--color-text-muted);
  font-size: 11px;
  opacity: 0;
  transform: translateY(-50%);
}

.file-panel__row:hover .file-panel__remove,
.file-panel__remove:focus-visible {
  opacity: 1;
}

.file-panel__remove:hover {
  color: var(--color-danger);
}

.file-panel__note {
  flex: none;
  margin: 0;
  padding: 7px 15px;
  border-top: 1px solid var(--color-border);
  color: var(--color-text-faint);
  font-size: 11px;
  line-height: 1.5;
}
</style>
