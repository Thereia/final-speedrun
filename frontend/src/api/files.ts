import http from './index'

/**
 * 笔记本文件 API。
 *
 * 契约来源：docs/adr-001-message-persistence.md 第六节 + 后端 T1 实现：
 * - POST /notebooks/{id}/files（multipart，字段名 file，没有 category）
 * - DELETE /notebooks/{id}/files/{file_id} → 204（引用归零才真删文件与切片）
 */

/** 上传响应：deduped=true 表示同一内容此前已入库，只补了笔记本关系 */
export type FileCategory = 'material' | 'exam'

export interface NotebookUploadResponse {
  file_id: string
  title: string
  chunk_count: number
  deduped: boolean
  category: FileCategory
}

/**
 * 上传文件到笔记本。
 *
 * @param onProgress 0-100 上传进度（Store 用来画进度条）
 */
export async function uploadNotebookFile(
  notebookId: string,
  file: File,
  categoryOrProgress: FileCategory | ((percent: number) => void) = 'material',
  onProgress?: (percent: number) => void,
): Promise<NotebookUploadResponse> {
  // 兼容旧调用：第三参传函数时视为进度回调，类别取默认值
  const category: FileCategory =
    typeof categoryOrProgress === 'function' ? 'material' : categoryOrProgress
  const progress =
    typeof categoryOrProgress === 'function' ? categoryOrProgress : onProgress
  const form = new FormData()
  form.append('file', file, file.name)
  form.append('category', category)

  const { data } = await http.post<NotebookUploadResponse>(
    `/notebooks/${encodeURIComponent(notebookId)}/files`,
    form,
    {
      timeout: 300_000, // 解析 + embedding 入库比普通请求慢
      onUploadProgress: (event) => {
        if (!progress || typeof event.total !== 'number' || event.total <= 0) {
          return
        }
        progress(Math.min(100, Math.round((event.loaded / event.total) * 100)))
      },
    },
  )
  return data
}

/** 从笔记本移除文件（只删关系；所有笔记本都不再引用时才删文件本体） */
export async function deleteNotebookFile(
  notebookId: string,
  fileId: string,
): Promise<void> {
  await http.delete(
    `/notebooks/${encodeURIComponent(notebookId)}/files/${encodeURIComponent(fileId)}`,
  )
}

/**
 * 取原文件二进制（打开 PDF 原文用）。
 *
 * 走 `responseType: 'blob'`，否则 axios 会按 JSON 解析二进制内容。
 * 失败照常由 apiClient 的响应拦截器收敛成 ApiRequestError 抛出。
 */
export async function downloadFileBlob(
  notebookId: string,
  fileId: string,
): Promise<Blob> {
  const { data } = await http.get<Blob>(
    `/notebooks/${encodeURIComponent(notebookId)}/files/${encodeURIComponent(fileId)}/raw`,
    { responseType: 'blob' },
  )
  return data
}

/**
 * 启用/停用文件在本笔记本的检索参与度。
 *
 * 停用不等于删除：文件仍在列表里，chunks 与其它笔记本的引用都不受影响，
 * 只是本笔记本的检索不再命中它。想「先放着不用」应该用它而不是删除。
 */
export async function setNotebookFileEnabled(
  notebookId: string,
  fileId: string,
  enabled: boolean,
): Promise<void> {
  await http.patch(`/notebooks/${notebookId}/files/${fileId}`, { enabled })
}

/** 某一页有几张图（页号 1 起） */
export interface FilePageImageCount {
  page_number: number
  count: number
}

/**
 * 这份 PDF 哪些页有图、各几张（S2）。
 *
 * `scanned=false` 表示这份文件**没抽过图**（S2 之前入库的老文件）：原文预览那里
 * 什么都不显示——「没抽过」不许演成「0 张图」。只提供「有图」这个事实，不给图片
 * 字节：图是给将来的多模态用的，不是给现在的 UI 用的。
 */
export interface FilePageImages {
  scanned: boolean
  pages: FilePageImageCount[]
}

export async function fetchFilePageImages(
  notebookId: string,
  fileId: string,
): Promise<FilePageImages> {
  const { data } = await http.get<FilePageImages>(
    `/notebooks/${encodeURIComponent(notebookId)}/files/${encodeURIComponent(fileId)}/page-images`,
  )
  return data
}
