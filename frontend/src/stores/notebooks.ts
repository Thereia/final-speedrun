import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import {
  createNotebook as createNotebookApi,
  deleteNotebook as deleteNotebookApi,
  getNotebook,
  listNotebooks,
  renameNotebook as renameNotebookApi,
} from '../api/notebooks'
import type { NotebookDetail, NotebookSummary } from '../api/notebooks'

/**
 * 笔记本 Store：列表 + 当前打开的笔记本（含文件列表）。
 *
 * 列表页与工作区共用同一份状态：从列表点进工作区时，先展示已有的摘要，
 * 再拉取详情补全文件列表；返回列表不重新请求，避免闪一下。
 */
export const useNotebooksStore = defineStore('notebooks', () => {
  /** 当前用户的笔记本卡片数据 */
  const notebooks = ref<NotebookSummary[]>([])
  /** 列表加载中 */
  const isLoading = ref(false)
  /** 单个笔记本详情加载中 */
  const isLoadingDetail = ref(false)
  /** 新建/改名/删除等写操作进行中 */
  const isSaving = ref(false)
  /** 最近一次失败的可读文案 */
  const errorMessage = ref<string | null>(null)
  /** 当前打开的笔记本详情（工作区用） */
  const currentNotebook = ref<NotebookDetail | null>(null)
  /** 当前打开的笔记本 ID */
  const currentNotebookId = ref<string | null>(null)

  const hasNotebooks = computed<boolean>(() => notebooks.value.length > 0)
  const notebookCount = computed<number>(() => notebooks.value.length)
  const files = computed(() => currentNotebook.value?.files ?? [])

  function messageOf(error: unknown, fallback: string): string {
    return error instanceof Error && error.message ? error.message : fallback
  }

  /** 拉取笔记本列表 */
  async function fetchNotebooks(): Promise<void> {
    isLoading.value = true
    errorMessage.value = null
    try {
      notebooks.value = (await listNotebooks()) ?? []
    } catch (error) {
      errorMessage.value = messageOf(error, '笔记本列表加载失败')
    } finally {
      isLoading.value = false
    }
  }

  /**
   * 新建笔记本；成功后插到列表最前面。
   * @returns 创建出的笔记本摘要（调用方拿 ID 直接进入工作区）；标题为空或请求失败返回 null
   */
  async function createNotebook(title: string): Promise<NotebookSummary | null> {
    const trimmed = title.trim()
    if (trimmed.length === 0 || isSaving.value) {
      return null
    }
    isSaving.value = true
    errorMessage.value = null
    try {
      const created = await createNotebookApi(trimmed)
      notebooks.value = [created, ...notebooks.value]
      return created
    } catch (error) {
      errorMessage.value = messageOf(error, '新建笔记本失败')
      return null
    } finally {
      isSaving.value = false
    }
  }

  /** 拉取单个笔记本详情（含文件列表），供工作区渲染 */
  async function fetchNotebook(notebookId: string): Promise<void> {
    currentNotebookId.value = notebookId
    currentNotebook.value = null
    isLoadingDetail.value = true
    errorMessage.value = null
    try {
      const detail = await getNotebook(notebookId)
      if (currentNotebookId.value === notebookId) {
        currentNotebook.value = detail
      }
    } catch (error) {
      if (currentNotebookId.value === notebookId) {
        errorMessage.value = messageOf(error, '笔记本加载失败')
      }
    } finally {
      if (currentNotebookId.value === notebookId) {
        isLoadingDetail.value = false
      }
    }
  }

  /** 改名；同时更新列表卡片与当前详情标题 */
  async function renameNotebook(notebookId: string, title: string): Promise<boolean> {
    const trimmed = title.trim()
    if (trimmed.length === 0 || isSaving.value) {
      return false
    }
    isSaving.value = true
    errorMessage.value = null
    try {
      const renamed = await renameNotebookApi(notebookId, trimmed)
      notebooks.value = notebooks.value.map((notebook) =>
        notebook.notebook_id === notebookId
          ? { ...notebook, title: renamed.title, updated_at: renamed.updated_at }
          : notebook,
      )
      if (currentNotebook.value?.notebook_id === notebookId) {
        currentNotebook.value = { ...currentNotebook.value, title: renamed.title }
      }
      return true
    } catch (error) {
      errorMessage.value = messageOf(error, '重命名失败')
      return false
    } finally {
      isSaving.value = false
    }
  }

  /** 删除笔记本；删的是当前打开的则一并清空工作区状态 */
  async function deleteNotebook(notebookId: string): Promise<boolean> {
    if (isSaving.value) {
      return false
    }
    isSaving.value = true
    errorMessage.value = null
    try {
      await deleteNotebookApi(notebookId)
      notebooks.value = notebooks.value.filter(
        (notebook) => notebook.notebook_id !== notebookId,
      )
      if (currentNotebookId.value === notebookId) {
        clearCurrent()
      }
      return true
    } catch (error) {
      errorMessage.value = messageOf(error, '删除笔记本失败')
      return false
    } finally {
      isSaving.value = false
    }
  }

  /** 清空当前工作区状态（返回列表时调用） */
  function clearCurrent(): void {
    currentNotebookId.value = null
    currentNotebook.value = null
    errorMessage.value = null
  }

  return {
    notebooks,
    isLoading,
    isLoadingDetail,
    isSaving,
    errorMessage,
    currentNotebook,
    currentNotebookId,
    hasNotebooks,
    notebookCount,
    files,
    fetchNotebooks,
    createNotebook,
    fetchNotebook,
    renameNotebook,
    deleteNotebook,
    clearCurrent,
  }
})
