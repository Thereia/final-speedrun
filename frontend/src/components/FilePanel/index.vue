<script setup lang="ts">
import { computed, onUnmounted, ref } from 'vue'
import { useFilesStore } from '../../stores/files'
import { useNotebooksStore } from '../../stores/notebooks'
import type { NotebookFile } from '../../api/notebooks'

const props = defineProps<{ notebookId: string }>()

const ACCEPTED_SUFFIXES = ['.pdf', '.docx']
/** PPT 单独给「怎么转」的指引：只回一句「不支持」用户没有下一步可做 */
const PPT_SUFFIXES = ['.ppt', '.pptx']
/** 上传结果提示的停留时长：够看清，又不至于一直挂在面板上 */
const FEEDBACK_TTL_MS = 4000

const filesStore = useFilesStore()
const notebooksStore = useNotebooksStore()

const fileInputRef = ref<HTMLInputElement | null>(null)
const isDragging = ref(false)
const feedback = ref<{ kind: 'success' | 'error'; text: string } | null>(null)
let feedbackTimer: ReturnType<typeof setTimeout> | null = null

const files = computed(() => filesStore.files)

function showFeedback(kind: 'success' | 'error', text: string): void {
  if (feedbackTimer !== null) {
    clearTimeout(feedbackTimer)
  }
  feedback.value = { kind, text }
  feedbackTimer = setTimeout(() => {
    feedback.value = null
    feedbackTimer = null
  }, FEEDBACK_TTL_MS)
}

function clearFeedback(): void {
  if (feedbackTimer !== null) {
    clearTimeout(feedbackTimer)
    feedbackTimer = null
  }
  feedback.value = null
}

onUnmounted(() => {
  if (feedbackTimer !== null) {
    clearTimeout(feedbackTimer)
    feedbackTimer = null
  }
})

/** 上传不再选类别：文件直接进当前笔记本 */
function openFilePicker(): void {
  fileInputRef.value?.click()
}

function inferSuffix(fileName: string): string {
  const index = fileName.lastIndexOf('.')
  return index >= 0 ? fileName.slice(index).toLowerCase() : ''
}

async function handleFile(file: File): Promise<void> {
  if (filesStore.isUploading) {
    return
  }

  const suffix = inferSuffix(file.name)
  if (!ACCEPTED_SUFFIXES.includes(suffix)) {
    // 拒绝的事实不变，但 PPT 用户多半手里就有原文件，告诉他另存为 PDF 就能继续
    showFeedback(
      'error',
      PPT_SUFFIXES.includes(suffix)
        ? '暂不支持 PPT。请先在 PowerPoint 里「另存为 PDF」再上传，这样才能正确解析文字与版式。'
        : '只支持 PDF 和 DOCX 格式',
    )
    return
  }

  clearFeedback()
  const result = await filesStore.upload(props.notebookId, file)
  if (result) {
    showFeedback(
      'success',
      result.deduped ? `已加入：${result.title}（内容已存在，直接复用）` : `已上传：${result.title}`,
    )
  } else {
    showFeedback('error', filesStore.errorMessage ?? '上传失败，请重试')
  }
}

function onFileChange(event: Event): void {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (file) {
    void handleFile(file)
  }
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
  const file = event.dataTransfer?.files[0]
  if (file) {
    void handleFile(file)
  }
}

/** 二次确认后从笔记本移除该文件（后端按引用计数决定是否真删文件本体） */
/** 停用只影响本笔记本检索，不删文件——所以用开关而不是删除 */
async function onToggle(file: NotebookFile, enabled: boolean): Promise<void> {
  const ok = await filesStore.toggleEnabled(props.notebookId, file.file_id, enabled)
  if (!ok) {
    showFeedback('error', filesStore.errorMessage ?? '切换文件状态失败')
  }
}

async function onDelete(file: NotebookFile): Promise<void> {
  if (filesStore.deletingFileId) {
    return
  }
  const confirmed = window.confirm(`从笔记本移除「${file.title}」吗？`)
  if (!confirmed) {
    return
  }
  clearFeedback()
  const removed = await filesStore.remove(props.notebookId, file.file_id)
  if (!removed) {
    showFeedback('error', filesStore.errorMessage ?? '删除文件失败')
  }
}
</script>

<template>
  <section class="file-panel" aria-label="笔记本文件">
    <header class="file-panel__header">
      <h2 class="file-panel__title">文件</h2>
      <span class="file-panel__count">{{ files.length }}</span>
    </header>

    <div class="file-panel__upload">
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
          @change="onFileChange"
        />
        <span class="file-panel__upload-text">
          {{
            filesStore.isUploading
              ? `上传中… ${filesStore.uploadProgress}%`
              : '点击或拖拽上传 PDF / DOCX'
          }}
        </span>
        <span class="file-panel__upload-hint">上传后直接作为本笔记本的检索来源</span>
      </div>

      <div
        v-if="filesStore.isUploading"
        class="file-panel__progress"
        role="progressbar"
        :aria-valuenow="filesStore.uploadProgress"
        aria-valuemin="0"
        aria-valuemax="100"
      >
        <div
          class="file-panel__progress-bar"
          :style="{ width: `${filesStore.uploadProgress}%` }"
        />
      </div>

      <p
        v-if="feedback"
        class="file-panel__feedback"
        :class="`file-panel__feedback--${feedback.kind}`"
        :role="feedback.kind === 'error' ? 'alert' : undefined"
      >
        {{ feedback.text }}
      </p>

      <p v-else-if="filesStore.errorMessage" class="file-panel__feedback file-panel__feedback--error" role="alert">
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
        <span class="file-panel__type" aria-hidden="true">{{ file.doc_type.toUpperCase() }}</span>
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
            {{ file.chunk_count }} 切片
            <template v-if="file.is_enabled === false"> · 已停用，不参与检索</template>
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
}

.file-panel__upload-hint {
  font-size: var(--font-size-aux);
}

.file-panel__progress {
  height: 6px;
  overflow: hidden;
  border-radius: 999px;
  background-color: var(--color-surface-2);
}

.file-panel__progress-bar {
  height: 100%;
  background-color: var(--color-accent);
  transition: width 0.2s ease;
}

.file-panel__feedback {
  margin: 0;
  font-size: var(--font-size-aux);
}

.file-panel__feedback--success {
  color: var(--color-success);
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
