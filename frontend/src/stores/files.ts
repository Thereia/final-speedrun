import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import { deleteNotebookFile, uploadNotebookFile } from '../api/files'
import type { NotebookUploadResponse } from '../api/files'
import { useNotebooksStore } from './notebooks'

/**
 * 当前笔记本的文件操作：上传、删除、进度与瞬时错误。
 *
 * 文件列表本身由 notebooks store 的 currentNotebook.files 持有（工作区进入时
 * 已经拉过详情），这里不复制一份，避免两处状态不同步；上传/删除后重新拉详情。
 */
export const useFilesStore = defineStore('files', () => {
  const notebooksStore = useNotebooksStore()

  /** 上传中（同一时刻只允许一个） */
  const isUploading = ref(false)
  /** 上传进度 0-100 */
  const uploadProgress = ref(0)
  /** 正在上传的文件名（进度条旁边显示） */
  const uploadingName = ref<string | null>(null)
  /** 正在删除的文件 ID（按钮据此禁用，避免重复提交） */
  const deletingFileId = ref<string | null>(null)
  /** 最近一次失败的可读文案 */
  const errorMessage = ref<string | null>(null)

  const files = computed(() => notebooksStore.files)

  function messageOf(error: unknown, fallback: string): string {
    return error instanceof Error && error.message ? error.message : fallback
  }

  /** 上传/删除后重新拉笔记本详情，让左栏列表与后端一致 */
  async function refresh(notebookId: string): Promise<void> {
    await notebooksStore.fetchNotebook(notebookId)
  }

  /**
   * 上传一个文件到笔记本。
   * @returns 上传响应；失败返回 null（错误文案已写入 errorMessage）
   */
  async function upload(
    notebookId: string,
    file: File,
  ): Promise<NotebookUploadResponse | null> {
    if (isUploading.value) {
      return null
    }
    isUploading.value = true
    uploadProgress.value = 0
    uploadingName.value = file.name
    errorMessage.value = null
    try {
      const result = await uploadNotebookFile(notebookId, file, (percent) => {
        uploadProgress.value = percent
      })
      await refresh(notebookId)
      return result
    } catch (error) {
      errorMessage.value = messageOf(error, '上传失败，请重试')
      return null
    } finally {
      isUploading.value = false
      uploadProgress.value = 0
      uploadingName.value = null
    }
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

  function clearError(): void {
    errorMessage.value = null
  }

  return {
    files,
    isUploading,
    uploadProgress,
    uploadingName,
    deletingFileId,
    errorMessage,
    upload,
    remove,
    clearError,
  }
})
