import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import {
  deleteNotebookFile,
  setNotebookFileEnabled,
  uploadNotebookFile,
} from '../api/files'
import { useNotebooksStore } from './notebooks'

/** 单个文件的上传状态：等待中 / 上传中 / 成功 / 失败 */
export type UploadStatus = 'pending' | 'uploading' | 'success' | 'failed'

/** 批量上传里一个文件的一行状态（队列顺序 = 用户选择的顺序） */
export interface UploadTask {
  id: string
  name: string
  status: UploadStatus
  /** 直接可显示的一行说明：失败带原因，去重命中写成中性说明 */
  message: string
}

// 与后端 services/file_service.py 的 SUPPORTED_SUFFIXES 一致。
// 前端这份只用于「类型不对就别打后端」，真正的权威仍是后端白名单。
const ACCEPTED_SUFFIXES = ['.pdf', '.docx', '.md', '.markdown', '.txt']
/** PPT 单独给「怎么转」的指引：只回一句「不支持」用户没有下一步可做 */
const PPT_SUFFIXES = ['.ppt', '.pptx']

function suffixOf(fileName: string): string {
  const index = fileName.lastIndexOf('.')
  return index >= 0 ? fileName.slice(index).toLowerCase() : ''
}

/**
 * 当前笔记本的文件操作：批量上传、删除、启停与瞬时错误。
 *
 * 文件列表本身由 notebooks store 的 currentNotebook.files 持有（工作区进入时
 * 已经拉过详情），这里不复制一份，避免两处状态不同步；上传/删除后重新拉详情。
 */
export const useFilesStore = defineStore('files', () => {
  const notebooksStore = useNotebooksStore()

  /**
   * 批量上传队列。
   *
   * 串行执行（一次只有一个文件在飞）：并发上传会让后端同时解析 + embedding，
   * 既拖慢整体也更容易撞上超时；串行还能让每个文件的状态一眼看清。
   */
  const uploadTasks = ref<UploadTask[]>([])
  /** 这批是否还在上传 */
  const isUploading = ref(false)
  /** 正在处理第几个（1 起）；0 = 没在传 */
  const uploadIndex = ref(0)
  /** 正在删除的文件 ID（按钮据此禁用，避免重复提交） */
  const deletingFileId = ref<string | null>(null)
  /** 正在切换启停状态的文件 id（防重复点击） */
  const togglingFileId = ref<string | null>(null)
  /** 最近一次删除/启停失败的可读文案（上传失败逐文件展示，不写这里） */
  const errorMessage = ref<string | null>(null)

  const files = computed(() => notebooksStore.files)

  /** 正在上传哪个文件、这批一共几个（用来显示「正在上传 2/5：xxx.pdf」） */
  const uploadCurrent = computed<{ index: number; total: number; name: string } | null>(() => {
    if (!isUploading.value || uploadIndex.value < 1) {
      return null
    }
    const task = uploadTasks.value[uploadIndex.value - 1]
    if (!task) {
      return null
    }
    return { index: uploadIndex.value, total: uploadTasks.value.length, name: task.name }
  })

  function messageOf(error: unknown, fallback: string): string {
    return error instanceof Error && error.message ? error.message : fallback
  }

  function patchTask(index: number, patch: Partial<Pick<UploadTask, 'status' | 'message'>>): void {
    uploadTasks.value = uploadTasks.value.map((task, taskIndex) =>
      taskIndex === index ? { ...task, ...patch } : task,
    )
  }

  /** 不支持的类型就地失败，给出下一步而不是只报「不支持」 */
  function unsupportedReason(suffix: string): string {
    return PPT_SUFFIXES.includes(suffix)
      ? '暂不支持 PPT。请先在 PowerPoint 里「另存为 PDF」再上传，这样才能正确解析文字与版式。'
      : '只支持 PDF、DOCX、Markdown（.md/.markdown）与 TXT 格式'
  }

  /** 上传/删除后重新拉笔记本详情，让左栏列表与后端一致 */
  async function refresh(notebookId: string): Promise<void> {
    await notebooksStore.fetchNotebook(notebookId)
  }

  /**
   * 批量上传：按选择的顺序逐个上传，单个失败不影响其余文件。
   *
   * 内容寻址去重（同用户同内容）是成功路径而不是错误：后端返回 deduped=true，
   * 这里给「已在笔记本中」这类中性说明，别让用户以为传挂了。
   */
  async function uploadMany(
    notebookId: string,
    selected: File[],
    category: 'material' | 'exam' = 'material',
  ): Promise<UploadTask[]> {
    if (isUploading.value || selected.length === 0) {
      return uploadTasks.value
    }

    const batchId = Date.now()
    uploadTasks.value = selected.map((file, index) => ({
      id: `upload-${batchId}-${index}`,
      name: file.name,
      status: 'pending' as UploadStatus,
      message: '等待中',
    }))
    uploadIndex.value = 0
    isUploading.value = true
    errorMessage.value = null
    let uploadedCount = 0

    try {
      for (let index = 0; index < selected.length; index += 1) {
        const file = selected[index]
        if (!file) {
          continue
        }
        uploadIndex.value = index + 1
        patchTask(index, { status: 'uploading', message: '上传中…' })

        const suffix = suffixOf(file.name)
        if (!ACCEPTED_SUFFIXES.includes(suffix)) {
          // 类型不对没必要打后端；直接标失败，继续下一个
          patchTask(index, { status: 'failed', message: `失败：${unsupportedReason(suffix)}` })
          continue
        }

        try {
          const result = await uploadNotebookFile(notebookId, file, category)
          uploadedCount += 1
          patchTask(index, {
            status: 'success',
            message: result.deduped
              ? '已在笔记本中（内容已存在）'
              : '已上传',
          })
        } catch (error) {
          patchTask(index, {
            status: 'failed',
            message: `失败：${messageOf(error, '上传失败，请重试')}`,
          })
        }
      }
    } finally {
      isUploading.value = false
      uploadIndex.value = 0
    }

    if (uploadedCount > 0) {
      await refresh(notebookId)
    }
    return uploadTasks.value
  }

  /** 收起上传队列（全部成功时由界面延时清掉；有失败就留着让用户看原因） */
  function clearUploadTasks(): void {
    uploadTasks.value = []
  }

  /** 从笔记本移除文件；成功后刷新列表 */
  async function remove(notebookId: string, fileId: string): Promise<boolean> {
    if (deletingFileId.value) {
      return false
    }
    deletingFileId.value = fileId
    errorMessage.value = null
    try {
      await deleteNotebookFile(notebookId, fileId)
      await refresh(notebookId)
      return true
    } catch (error) {
      errorMessage.value = messageOf(error, '删除文件失败')
      return false
    } finally {
      deletingFileId.value = null
    }
  }

  /** 启用/停用某文件；成功后刷新列表以同步 is_enabled */
  async function toggleEnabled(notebookId: string, fileId: string, enabled: boolean): Promise<boolean> {
    if (togglingFileId.value) {
      return false
    }
    togglingFileId.value = fileId
    errorMessage.value = null
    try {
      await setNotebookFileEnabled(notebookId, fileId, enabled)
      await refresh(notebookId)
      return true
    } catch (error) {
      errorMessage.value = messageOf(error, enabled ? '启用文件失败' : '停用文件失败')
      return false
    } finally {
      togglingFileId.value = null
    }
  }

  function clearError(): void {
    errorMessage.value = null
  }

  return {
    files,
    uploadTasks,
    isUploading,
    uploadIndex,
    uploadCurrent,
    deletingFileId,
    togglingFileId,
    errorMessage,
    uploadMany,
    clearUploadTasks,
    remove,
    toggleEnabled,
    clearError,
  }
})
