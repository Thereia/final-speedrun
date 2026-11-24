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
              <small>PDF / DOCX · 切块并向量化，参与检索</small>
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
        accept=".pdf,.docx"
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
        <div class="file-panel__group">
          <span>课件</span>
          <span class="file-panel__badge file-panel__badge--v">向量检索</span>
        </div>
        <p v-if="materialFiles.length === 0" class="file-panel__empty">
          还没有课件，点右上角「上传」放课件。
        </p>
        <div
          v-for="file in materialFiles"
          :key="file.file_id"
          class="file-panel__row"
        >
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
          <span class="file-panel__meta">{{ file.chunk_count }} 切片</span>
          <button
            type="button"
            class="file-panel__remove"
            :disabled="filesStore.deletingFileId !== null"
            @click="onDelete(file)"
          >
            移除
          </button>
        </div>

        <div class="file-panel__group file-panel__group--gap">
          <span>试卷 / 作业</span>
          <span class="file-panel__badge file-panel__badge--p">按页读取</span>
        </div>
        <p v-if="examFiles.length === 0" class="file-panel__empty">
          还没有试卷 / 作业，点右上角「上传」放试卷。
        </p>
        <div v-for="file in examFiles" :key="file.file_id" class="file-panel__row">
          <span class="file-panel__no-check" />
          <span class="file-panel__name" :title="file.title">{{ file.title }}</span>
          <span class="file-panel__meta">按页</span>
          <button
            type="button"
            class="file-panel__remove"
            :disabled="filesStore.deletingFileId !== null"
            @click="onDelete(file)"
          >
            移除
          </button>
        </div>
      </template>
    </div>

    <p class="file-panel__note">课件参与向量检索；试卷不切块，模型按文件名与页码读取。</p>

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

.file-panel__no-check {
  width: 14px;
  flex: 0 0 14px;
}

.file-panel__name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  color: var(--color-text);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.file-panel__meta {
  flex: none;
  color: var(--color-text-faint);
  font-size: 11px;
  white-space: nowrap;
}

/* 移除是覆盖式按钮：不占常驻宽度，元信息才能像原型那样贴右 */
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

.file-panel__row:hover .file-panel__meta {
  visibility: hidden;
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
