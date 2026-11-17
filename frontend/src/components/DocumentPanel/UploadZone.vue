<script setup lang="ts">
import { computed, onUnmounted, ref } from 'vue'
import { useDocumentsStore } from '../../stores/documents'

const CATEGORY_OPTIONS = ['课件', '试卷', '作业'] as const
const ACCEPTED_SUFFIXES = ['.pdf', '.docx']
/** 上传结果提示的停留时长：够看清，又不至于一直挂在面板上 */
const FEEDBACK_TTL_MS = 4000

const documentsStore = useDocumentsStore()

const fileInputRef = ref<HTMLInputElement | null>(null)
const category = ref<string>('课件')
const isDragging = ref(false)
const isUploading = ref(false)
const feedback = ref<{ kind: 'success' | 'error'; text: string } | null>(null)
/** 自动消失的定时器；新提示会重置它，组件卸载时清掉 */
let feedbackTimer: ReturnType<typeof setTimeout> | null = null

const progress = computed<number>(() => documentsStore.uploadProgress)

/** 展示一条上传结果提示，并在 4 秒后自动消失 */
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

/** 立即收起旧提示（开始新一轮上传时用），同时取消它的自动消失定时器 */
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

/** 打开系统文件选择框（EmptyState 点击时由父组件调用） */
function openFilePicker(): void {
  fileInputRef.value?.click()
}

function inferSuffix(fileName: string): string {
  const index = fileName.lastIndexOf('.')
  return index >= 0 ? fileName.slice(index).toLowerCase() : ''
}

async function handleFile(file: File): Promise<void> {
  if (isUploading.value) {
    return
  }

  if (!ACCEPTED_SUFFIXES.includes(inferSuffix(file.name))) {
    showFeedback('error', '只支持 PDF 和 DOCX 格式')
    return
  }

  isUploading.value = true
  clearFeedback()
  try {
    const result = await documentsStore.upload(file, category.value)
    if (result) {
      showFeedback('success', `已上传：${result.title}`)
    } else {
      showFeedback('error', documentsStore.errorMessage ?? '上传失败，请重试')
    }
  } finally {
    isUploading.value = false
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
  if (!isUploading.value) {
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

defineExpose({ openFilePicker })
</script>

<template>
  <div class="upload-zone">
    <div
      class="upload-zone__dropzone"
      :class="{ 'upload-zone__dropzone--dragging': isDragging }"
      role="button"
      tabindex="0"
      aria-label="上传文档"
      @click="openFilePicker"
      @keydown.enter="openFilePicker"
      @keydown.space.prevent="openFilePicker"
      @dragover="onDragOver"
      @dragleave="onDragLeave"
      @drop="onDrop"
    >
      <input
        ref="fileInputRef"
        class="upload-zone__input"
        type="file"
        accept=".pdf,.docx"
        @change="onFileChange"
      />
      <span class="upload-zone__icon" aria-hidden="true">⬆️</span>
      <span class="upload-zone__text">
        {{ isUploading ? '上传中...' : '点击或拖拽文件到此处上传' }}
      </span>
      <span class="upload-zone__hint">支持 PDF / DOCX</span>
    </div>

    <div class="upload-zone__row">
      <label class="upload-zone__category">
        <span>类别</span>
        <select v-model="category" :disabled="isUploading">
          <option v-for="item in CATEGORY_OPTIONS" :key="item" :value="item">{{ item }}</option>
        </select>
      </label>
    </div>

    <div v-if="isUploading" class="upload-zone__progress" role="progressbar" :aria-valuenow="progress" aria-valuemin="0" aria-valuemax="100">
      <div class="upload-zone__progress-bar" :style="{ width: `${progress}%` }" />
      <span class="upload-zone__progress-text">{{ progress }}%</span>
    </div>

    <p v-if="feedback" class="upload-zone__feedback" :class="`upload-zone__feedback--${feedback.kind}`">
      {{ feedback.text }}
    </p>
  </div>
</template>

<style scoped>
.upload-zone {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px;
  border-bottom: 1px solid var(--color-border);
}

.upload-zone__dropzone {
  position: relative;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  padding: 18px 12px;
  border: 1px dashed var(--color-border);
  border-radius: var(--radius-md);
  color: var(--color-text-muted);
  text-align: center;
  transition:
    border-color 0.15s ease,
    background-color 0.15s ease;
}

.upload-zone__dropzone:hover,
.upload-zone__dropzone--dragging {
  border-color: var(--color-accent);
  background-color: var(--color-accent-soft);
}

.upload-zone__input {
  display: none;
}

.upload-zone__icon {
  font-size: 20px;
  line-height: 1;
}

.upload-zone__text {
  font-size: 13px;
  color: var(--color-text);
}

.upload-zone__hint {
  font-size: 12px;
}

.upload-zone__row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.upload-zone__category {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--color-text-muted);
}

.upload-zone__category select {
  padding: 4px 8px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: var(--color-surface-2);
  font-size: 12px;
}

.upload-zone__progress {
  position: relative;
  height: 18px;
  overflow: hidden;
  border-radius: var(--radius-sm);
  background-color: var(--color-surface-2);
}

.upload-zone__progress-bar {
  height: 100%;
  background-color: var(--color-accent);
  transition: width 0.2s ease;
}

.upload-zone__progress-text {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 11px;
  color: var(--color-text);
}

.upload-zone__feedback {
  margin: 0;
  font-size: 12px;
}

.upload-zone__feedback--success {
  color: var(--color-success);
}

.upload-zone__feedback--error {
  color: var(--color-danger);
}
</style>
