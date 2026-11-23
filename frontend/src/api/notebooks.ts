import http from './index'

/**
 * 笔记本 API 客户端。
 *
 * 契约来源：docs/adr-001-message-persistence.md 第六节。
 * 归属人由后端从 JWT 取，前端不传 user_id。
 */

/** 列表 / 卡片用的笔记本摘要 */
export interface NotebookSummary {
  notebook_id: string
  title: string
  created_at: string
  updated_at: string
  /** 笔记本内文件数（来源数） */
  file_count: number
}

/** 笔记本内的文件（GET /notebooks/{id} 的 files 元素） */
export interface NotebookFile {
  file_id: string
  title: string
  doc_type: string
  /** material = 课件（进检索）；exam = 试卷/作业（原文，不进检索） */
  category?: 'material' | 'exam'
  chunk_count: number
  added_at: string
  /** 是否参与本笔记本检索；停用不等于删除 */
  is_enabled?: boolean
}

/** 单个笔记本详情（含文件列表） */
export interface NotebookDetail {
  notebook_id: string
  title: string
  created_at: string
  files: NotebookFile[]
}

export interface ListNotebooksResponse {
  notebooks: NotebookSummary[]
}

/** POST /notebooks 的响应（契约里没有 updated_at，用 created_at 兜底） */
interface CreateNotebookResponse {
  notebook_id: string
  title: string
  created_at: string
  file_count: number
}

/** 契约：GET /notebooks —— 当前用户的笔记本，按更新时间倒序由后端决定 */
export async function listNotebooks(): Promise<NotebookSummary[]> {
  const { data } = await http.get<ListNotebooksResponse>('/notebooks')
  return data.notebooks ?? []
}

/** POST /notebooks —— 新建笔记本 */
export async function createNotebook(title: string): Promise<NotebookSummary> {
  const { data } = await http.post<CreateNotebookResponse>('/notebooks', { title })
  return {
    notebook_id: data.notebook_id,
    title: data.title,
    created_at: data.created_at,
    updated_at: data.created_at,
    file_count: data.file_count ?? 0,
  }
}

/** GET /notebooks/{notebook_id} —— 单个笔记本（含文件列表） */
export async function getNotebook(notebookId: string): Promise<NotebookDetail> {
  const { data } = await http.get<NotebookDetail>(
    `/notebooks/${encodeURIComponent(notebookId)}`,
  )
  return data
}

/**
 * PATCH /notebooks/{notebook_id} —— 改名。
 *
 * 契约写的是「同 GET 单体的精简版」，前端只需要 id/title；
 * updated_at 缺失时用当前时间兜底（列表排序的本地近似）。
 */
export async function renameNotebook(
  notebookId: string,
  title: string,
): Promise<{ notebook_id: string; title: string; updated_at: string }> {
  const { data } = await http.patch<{
    notebook_id: string
    title: string
    created_at?: string
    updated_at?: string
  }>(`/notebooks/${encodeURIComponent(notebookId)}`, { title })
  return {
    notebook_id: data.notebook_id,
    title: data.title,
    updated_at: data.updated_at ?? new Date().toISOString(),
  }
}

/** DELETE /notebooks/{notebook_id} → 204 */
export async function deleteNotebook(notebookId: string): Promise<void> {
  await http.delete(`/notebooks/${encodeURIComponent(notebookId)}`)
}
