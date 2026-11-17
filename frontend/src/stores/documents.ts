import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import { deleteDocument as deleteDocumentApi, listDocuments, uploadDocument } from '../api/documents'
import type { Document, UploadResponse } from '../types'

/**
 * 文档 Store：文档列表 + 勾选状态 + 上传状态。
 *
 * 组件只读写这里的状态，不直接调 API。
 * `selectedIds` 是聊天过滤的唯一数据源（chat store 的 send 会读取它）。
 */
export const useDocumentsStore = defineStore('documents', () => {
  /** 完整文档列表 */
  const documents = ref<Document[]>([])
  /** 已选中的 document_id */
  const selectedIds = ref<Set<string>>(new Set<string>())
  /** 列表加载中 */
  const isLoading = ref(false)
  /** 上传进度 0-100 */
  const uploadProgress = ref(0)
  /** 最近一次失败的可读文案（错误提示由全局拦截器弹出，这里供面板内联展示） */
  const errorMessage = ref<string | null>(null)
  /** 正在删除的文档 ID（删除按钮据此禁用，避免重复提交） */
  const deletingId = ref<string | null>(null)

  /** 选中项数组（Set 不便直接序列化进请求体） */
  const selectedIdList = computed<string[]>(() => [...selectedIds.value])
  const hasSelection = computed<boolean>(() => selectedIds.value.size > 0)

  /**
   * 刷新文档列表。
   * @param category 按类别过滤（课件/试卷/作业），不传返回全部
   */
  async function fetchDocuments(category?: string): Promise<void> {
    isLoading.value = true
    errorMessage.value = null
    try {
      const response = await listDocuments(category)
      documents.value = response.documents

      // 列表刷新后剔除已不存在的选中项，避免把脏 ID 发给后端
      const validIds = new Set(response.documents.map((doc) => doc.document_id))
      selectedIds.value = new Set(
        [...selectedIds.value].filter((id) => validIds.has(id)),
      )
    } catch (error) {
      errorMessage.value = error instanceof Error ? error.message : '文档列表加载失败'
    } finally {
      isLoading.value = false
    }
  }

  /** 切换单篇文档的选中状态 */
  function toggleSelect(id: string): void {
    const next = new Set(selectedIds.value)
    if (next.has(id)) {
      next.delete(id)
    } else {
      next.add(id)
    }
    selectedIds.value = next
  }

  /** 全选当前列表 */
  function selectAll(): void {
    selectedIds.value = new Set(documents.value.map((doc) => doc.document_id))
  }

  /** 清空选中 */
  function clearSelection(): void {
    selectedIds.value = new Set<string>()
  }

  /** 判断某篇文档是否被选中（供复选框渲染） */
  function isSelected(id: string): boolean {
    return selectedIds.value.has(id)
  }

  /**
   * 上传文档；成功后自动刷新列表。
   * @returns 上传响应，失败时返回 null（错误已写入 errorMessage）
   */
  async function upload(file: File, category = '课件'): Promise<UploadResponse | null> {
    uploadProgress.value = 0
    errorMessage.value = null
    try {
      const response = await uploadDocument(file, category, (percent) => {
        uploadProgress.value = percent
      })
      await fetchDocuments()
      return response
    } catch (error) {
      errorMessage.value = error instanceof Error ? error.message : '上传失败'
      return null
    } finally {
      uploadProgress.value = 0
    }
  }

  /**
   * 删除文档（后端级联删除切片与向量）。
   *
   * 成功后只从本地列表与选中集合里移除该项，不重新拉列表——
   * 删除是明确的单项操作，重拉列表会让用户刚删完的列表闪一下。
   * @returns 是否删除成功；失败时错误已写入 errorMessage
   */
  async function deleteDocument(id: string): Promise<boolean> {
    if (deletingId.value) {
      return false
    }
    deletingId.value = id
    errorMessage.value = null
    try {
      await deleteDocumentApi(id)
      documents.value = documents.value.filter((doc) => doc.document_id !== id)
      if (selectedIds.value.has(id)) {
        const next = new Set(selectedIds.value)
        next.delete(id)
        selectedIds.value = next
      }
      return true
    } catch (error) {
      errorMessage.value = error instanceof Error ? error.message : '文档删除失败'
      return false
    } finally {
      deletingId.value = null
    }
  }

  return {
    documents,
    selectedIds,
    isLoading,
    uploadProgress,
    errorMessage,
    deletingId,
    selectedIdList,
    hasSelection,
    fetchDocuments,
    toggleSelect,
    selectAll,
    clearSelection,
    isSelected,
    upload,
    deleteDocument,
  }
})
