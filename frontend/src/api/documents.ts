import http from './index'
import type { ListDocumentsResponse, SearchResponse, UploadResponse } from '../types'

/**
 * 获取文档列表。
 *
 * GET /api/documents/list?user_id=&category=
 * - userId 不传时后端使用默认用户 default_user
 * - category 不传时返回全部类别（课件/试卷/作业）
 */
export async function listDocuments(
  userId?: string,
  category?: string,
): Promise<ListDocumentsResponse> {
  const { data } = await http.get<ListDocumentsResponse>('/documents/list', {
    params: { user_id: userId, category },
  })
  return data
}

/**
 * 上传课程文档（PDF / DOCX），后端解析 + 切片 + 向量化入库。
 *
 * POST /api/documents/upload?user_id=&category=（file 走 multipart/form-data）
 *
 * 第 4 个参数 onProgress 为可选扩展：Store 需要 0-100 的上传进度，
 * 设计文档规定的三个入参保持不变。
 */
export async function uploadDocument(
  file: File,
  userId?: string,
  category?: string,
  onProgress?: (percent: number) => void,
): Promise<UploadResponse> {
  const form = new FormData()
  form.append('file', file, file.name)

  const { data } = await http.post<UploadResponse>('/documents/upload', form, {
    params: { user_id: userId, category },
    timeout: 300_000, // 解析 + embedding 入库比普通请求慢
    onUploadProgress: (event) => {
      if (!onProgress || typeof event.total !== 'number' || event.total <= 0) {
        return
      }
      onProgress(Math.min(100, Math.round((event.loaded / event.total) * 100)))
    },
  })
  return data
}

/**
 * 向量语义检索文档切片。
 *
 * GET /api/documents/search?query=&user_id=&limit=
 *
 * 注意：这里只覆盖设计文档列出的三个参数；文档过滤检索走
 * POST /api/chat/ 的 document_ids（Agent 内部完成）。
 */
export async function searchDocuments(
  query: string,
  userId?: string,
  limit?: number,
): Promise<SearchResponse> {
  const { data } = await http.get<SearchResponse>('/documents/search', {
    params: { query, user_id: userId, limit },
  })
  return data
}
