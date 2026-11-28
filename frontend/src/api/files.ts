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

/**
 * 一份资料的知识点清单（Q2）。
 *
 * 状态是**后端的事实**，前端只负责翻译成话：`ok` 有清单、`empty` 有文字但没提炼出
 * 东西、`no_text_layer` 扫描件、`failed` 这次没成（下次出题再试）、`gave_up` 连续
 * 失败到上限、`missing` 还没提炼过（折叠区就不出现）。
 *
 * 接口**只读**：打开详情页不会触发现场提炼——那是出题时的事，而且一份教材要几十秒。
 */
export type FileKnowledgePointStatus =
  | 'ok'
  | 'empty'
  | 'no_text_layer'
  | 'failed'
  | 'gave_up'
  | 'missing'

/**
 * 这个知识点以前考过的一道真题（S5）。
 *
 * 只读参考：试卷不再是出题来源，它切成题之后挂到知识点上，标明「这个点考过什么」。
 * 后端**不返回**题干与答案（40 个点 × 3 道就是几十 KB），列表只要这四项。
 */
export interface ReferenceQuestion {
  /** 第几题（大题号） */
  number: number
  /** 第几问；0 = 这道题没有小问 */
  sub_number: number
  /** 这一题从第几页开始 */
  page_from: number | null
  /** 哪份卷（本笔记本里的展示名）；文件被删了是 null，那时只显示题号 */
  file_name: string | null
}

export interface FileKnowledgePointItem {
  point: string
  chapter: string
  /** PDF 有页码；DOCX 没有这一列，恒 null */
  page: number | null
  /**
   * 笔记本级知识点那一行的 id（`notebook_knowledge_points.id`）。
   * 参考题就是按它查的；老行没有它（null）。
   */
  point_id?: string | null
  /** S5：这个点以前考过的真题。没切过卷、没标过就是空数组 */
  reference_questions?: ReferenceQuestion[]
}

export interface FileKnowledgePoints {
  status: FileKnowledgePointStatus
  /** true = 只提炼了前 10 批（超出部分没覆盖），要如实告诉用户 */
  truncated: boolean
  points: FileKnowledgePointItem[]
  batch_total: number
  batch_done: number
}

export async function fetchFileKnowledgePoints(
  notebookId: string,
  fileId: string,
): Promise<FileKnowledgePoints> {
  const { data } = await http.get<FileKnowledgePoints>(
    `/notebooks/${encodeURIComponent(notebookId)}/files/${encodeURIComponent(fileId)}/knowledge-points`,
  )
  return data
}
