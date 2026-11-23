<script setup lang="ts">
import { computed, onUnmounted, ref } from 'vue'
import ConfirmDialog from '../ui/ConfirmDialog.vue'
import { useFilesStore } from '../../stores/files'
import type { UploadTask } from '../../stores/files'
import { useNotebooksStore } from '../../stores/notebooks'
import type { NotebookFile } from '../../api/notebooks'

const props = defineProps<{ notebookId: string }>()

/** 全部成功的队列停一会儿再收起：够看清，又不至于一直挂在面板上 */
const QUEUE_HIDE_DELAY_MS = 6000

const filesStore = useFilesStore()
const notebooksStore = useNotebooksStore()

const fileInputRef = ref<HTMLInputElement | null>(null)
/** 本次上传的用途：课件进向量检索，试卷只存原文 */
const uploadCategory = ref<'material' | 'exam'>('material')
const isDragging = ref(false)
/** 等待二次确认的文件；null 表示确认弹层没打开 */
const pendingDelete = ref<NotebookFile | null>(null)
let queueTimer: ReturnType<typeof setTimeout> | null = null

const files = computed(() => filesStore.files)
const uploadCurrent = computed(() => filesStore.uploadCurrent)
const deleteMessage = computed(() =>
  pendingDelete.value ? `从笔记本移除「${pendingDelete.value.title}」吗？` : '',
)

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

/** 文件直接进当前笔记本；用途由上方两个按钮决定 */
function openFilePicker(): void {
  fileInputRef.value?.click()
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

function onDragOver(event: DragEvent): void {
  event.preventDefault()
  if (!filesStore.isUploading) {
    isDragging.value = true
  }
}

function onDragLeave(): void {
  isDragging.value = false
}

function onDrop(event: DragEvent): void {
  event.preventDefault()
  isDragging.value = false
  if (filesStore.isUploading) {
    return
  }
  void handleFiles(event.dataTransfer?.files)
}

/** 二次确认后从笔记本移除该文件（后端按引用计数决定是否真删文件本体） */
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
</script>

<template>
  <section class="file-panel" aria-label="笔记本文件">
    <header class="file-panel__header">
      <h2 class="file-panel__title">文件</h2>
      <span class="file-panel__count">{{ files.length }}</span>
    </header>

    <div class="file-panel__upload">
      <div class="file-panel__category" role="group" aria-label="上传类型">
        <button
          type="button"
          class="file-panel__category-btn"
          :class="{ 'file-panel__category-btn--active': uploadCategory === 'material' }"
          :aria-pressed="uploadCategory === 'material'"
          @click="uploadCategory = 'material'"
        >
          课件
        </button>
        <button
          type="button"
          class="file-panel__category-btn"
          :class="{ 'file-panel__category-btn--active': uploadCategory === 'exam' }"
          :aria-pressed="uploadCategory === 'exam'"
          @click="uploadCategory = 'exam'"
        >
          试卷 / 作业
        </button>
      </div>

      <div
        class="file-panel__dropzone"
        :class="{ 'file-panel__dropzone--dragging': isDragging }"
        role="button"
        tabindex="0"
        aria-label="上传文件"
        @click="openFilePicker"
        @keydown.enter="openFilePicker"
        @keydown.space.prevent="openFilePicker"
        @dragover="onDragOver"
        @dragleave="onDragLeave"
        @drop="onDrop"
      >
        <input
          ref="fileInputRef"
          class="file-panel__input"
          type="file"
          accept=".pdf,.docx"
          multiple
          @change="onFileChange"
        />
        <span class="file-panel__upload-text">
          <template v-if="uploadCurrent">
            正在上传 {{ uploadCurrent.index }}/{{ uploadCurrent.total }}：{{ uploadCurrent.name }}
          </template>
          <template v-else>点击或拖拽上传 PDF / DOCX</template>
        </span>
        <span class="file-panel__upload-hint">
          {{ uploadCategory === 'material' ? '课件会切块并参与检索' : '试卷只存原文，提问时整份读取，不做检索' }}
        </span>
      </div>

      <!--
        队列逐文件给状态：不画进度条（拿不到真实进度的阶段画出来就是假的），
        只显示「正在上传 2/5：xxx.pdf」+ 每个文件自己的结果。
      -->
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

      <p v-if="filesStore.errorMessage" class="file-panel__feedback file-panel__feedback--error" role="alert">
        {{ filesStore.errorMessage }}
      </p>
    </div>

    <p v-if="notebooksStore.isLoadingDetail && files.length === 0" class="file-panel__status">
      加载中…
    </p>

    <p v-else-if="files.length === 0" class="file-panel__status">
      这个笔记本还没有文件，上传 PDF / DOCX 开始。
    </p>

    <ul v-else class="file-panel__list">
      <li v-for="file in files" :key="file.file_id" class="file-panel__item">
        <span class="file-panel__type" aria-hidden="true">
          {{ file.category === 'exam' ? '试卷' : file.doc_type.toUpperCase() }}
        </span>
        <label class="file-panel__toggle">
          <input
            type="checkbox"
            :checked="file.is_enabled !== false"
            :disabled="filesStore.togglingFileId !== null"
            :aria-label="`${file.is_enabled === false ? '启用' : '停用'}文件 ${file.title}`"
            @change="onToggle(file, ($event.target as HTMLInputElement).checked)"
          />
        </label>
        <span class="file-panel__body">
          <span
            class="file-panel__name"
            :class="{ 'file-panel__name--off': file.is_enabled === false }"
            :title="file.title"
          >{{ file.title }}</span>
          <span class="file-panel__meta">
            <template v-if="file.category === 'exam'">{{ file.chunk_count }} 段原文，不参与检索</template>
            <template v-else>
              {{ file.chunk_count }} 切片
              <template v-if="file.is_enabled === false"> · 已停用，不参与检索</template>
            </template>
          </span>
        </span>
        <button
          type="button"
          class="file-panel__delete"
          :disabled="filesStore.deletingFileId !== null"
          :aria-label="`删除文件 ${file.title}`"
          @click="onDelete(file)"
        >
          {{ filesStore.deletingFileId === file.file_id ? '移除中…' : '移除' }}
        </button>
      </li>
    </ul>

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
  flex: none;
  flex-direction: column;
  max-height: 60%;
  min-height: 0;
  border-bottom: 1px solid var(--color-border);
}

.file-panel__header {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  padding: 12px 12px 10px;
}

.file-panel__title {
  margin: 0;
  font-size: var(--font-size-title);
  font-weight: 600;
  letter-spacing: 0.3px;
}

.file-panel__count {
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
}

.file-panel__upload {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 0 12px 10px;
}

.file-panel__category {
  display: flex;
  gap: 6px;
  padding: 8px 12px 0;
}

.file-panel__category-btn {
  flex: 1;
  padding: 5px 8px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
  cursor: pointer;
}

.file-panel__category-btn--active {
  border-color: var(--color-accent);
  color: var(--color-text);
  background: var(--color-surface-2);
}

.file-panel__dropzone {
  position: relative;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 3px;
  padding: 14px 10px;
  border: 1px dashed var(--color-border);
  border-radius: var(--radius-md);
  color: var(--color-text-muted);
  text-align: center;
  transition:
    border-color 0.15s ease,
    background-color 0.15s ease;
}

.file-panel__dropzone:hover,
.file-panel__dropzone--dragging {
  border-color: var(--color-accent);
  background-color: var(--color-accent-soft);
}

.file-panel__input {
  display: none;
}

.file-panel__upload-text {
  color: var(--color-text);
  font-size: var(--font-size-ui);
  overflow-wrap: anywhere;
}

.file-panel__upload-hint {
  font-size: var(--font-size-aux);
}

/* 上传队列：逐文件一行状态，失败行用危险色，成功行用弱化的成功色 */
.file-panel__queue {
  margin: 0;
  padding: 0;
  /* 文件多的时候别把下面的文件列表整个挤掉 */
  max-height: 120px;
  overflow-y: auto;
  list-style: none;
}

.file-panel__queue-item {
  display: flex;
  align-items: baseline;
  gap: 8px;
  padding: 3px 0;
  border-top: 1px dashed var(--color-border);
  font-size: var(--font-size-aux);
  line-height: 1.6;
}

.file-panel__queue-name {
  flex: 0 1 auto;
  min-width: 0;
  overflow: hidden;
  color: var(--color-text);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.file-panel__queue-message {
  flex: 1 1 auto;
  min-width: 0;
  color: var(--color-text-muted);
  overflow-wrap: anywhere;
}

.file-panel__queue-item--uploading .file-panel__queue-message {
  color: var(--color-accent);
}

.file-panel__queue-item--success .file-panel__queue-message {
  color: var(--color-success);
}

.file-panel__queue-item--failed .file-panel__queue-message {
  color: var(--color-danger);
}

.file-panel__feedback {
  margin: 0;
  font-size: var(--font-size-aux);
}

.file-panel__feedback--error {
  color: var(--color-danger);
}

.file-panel__status {
  margin: 0;
  padding: 10px 12px 14px;
  color: var(--color-text-muted);
  font-size: var(--font-size-ui);
  line-height: 1.6;
}

.file-panel__list {
  flex: 1 1 auto;
  min-height: 0;
  margin: 0;
  padding: 0 0 6px;
  overflow-y: auto;
  list-style: none;
}

.file-panel__item {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 7px 12px;
}

.file-panel__item:hover {
  background-color: var(--color-surface-3);
}

.file-panel__type {
  flex: none;
  margin-top: 1px;
  padding: 1px 5px;
  border-radius: 4px;
  background-color: var(--color-surface-3);
  color: var(--color-text-muted);
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 0.5px;
  line-height: 1.5;
}

.file-panel__toggle {
  display: flex;
  align-items: center;
  flex: 0 0 auto;
}

.file-panel__name--off {
  opacity: 0.5;
  text-decoration: line-through;
}

.file-panel__body {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.file-panel__name {
  overflow: hidden;
  color: var(--color-text);
  font-size: var(--font-size-ui);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.file-panel__meta {
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
}

.file-panel__delete {
  flex: none;
  align-self: center;
  padding: 2px 7px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
  opacity: 0.6;
  transition:
    opacity 0.12s ease,
    color 0.12s ease,
    border-color 0.12s ease;
}

.file-panel__item:hover .file-panel__delete,
.file-panel__delete:focus-visible {
  opacity: 1;
}

.file-panel__delete:hover:not(:disabled) {
  border-color: rgba(248, 113, 113, 0.45);
  color: var(--color-danger);
}

.file-panel__delete:disabled {
  cursor: not-allowed;
  opacity: 0.4;
}

/*
 * 触屏才放大命中区域：桌面保持现在的视觉尺寸。
 * 勾选框与「移除」都用伪元素向外扩，不把整行列表项强行拉到 44px 高，
 * 否则文件列表在手机上会变得很稀。
 */
@media (pointer: coarse) {
  .file-panel__dropzone {
    min-height: 44px;
  }

  /*
   * 勾选框：本身只有 ~20px，用 44px 高的 label 承接点击，再用负 margin 抵掉
   * 多出来的高度，行为高度不变（不加高整行却拿到完整命中区）。
   * 宽度靠伪元素左右各扩 9px，避免挤压文件名。
   */
  .file-panel__toggle {
    position: relative;
    justify-content: center;
    min-width: 44px;
    min-height: 44px;
    margin: -9px 0;
  }

  .file-panel__toggle::before {
    content: '';
    position: absolute;
    inset: 0 -9px;
  }

  .file-panel__toggle input {
    width: 20px;
    height: 20px;
  }

  .file-panel__delete {
    position: relative;
    padding: 6px 10px;
  }

  .file-panel__delete::before {
    content: '';
    position: absolute;
    inset: -8px -6px;
  }
}
</style>
