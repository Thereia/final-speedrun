import http from './index'

/**
 * 笔记本 API 客户端。
 *
 * 契约来源：docs/adr-001-message-persistence.md 第六节。
 * 归属人由后端从 JWT 取，前端不传 user_id。
 * 一本笔记本就是一段对话：标题、置顶、归档都在 PATCH /notebooks/{id} 上，
 * 没有第二层 conversation id。
 */

/** 列表 / 卡片用的笔记本摘要 */
export interface NotebookSummary {
  notebook_id: string
  title: string
  created_at: string
  updated_at: string
  /** 最后一次对话时间；没聊过时是 null（列表按它排序） */
  last_message_at: string | null
  /** 笔记本内文件数（来源数） */
  file_count: number
  /** 笔记本内的消息条数（一对 user/assistant 记 2） */
  message_count: number
  /** 置顶笔记本排最前；前端据此渲染图钉状态 */
  is_pinned: boolean
  /** 已归档笔记本仍在列表里（前端自己分组） */
  is_archived: boolean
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
  /**
   * 试卷怎么导入的（P2 §7）：`null` = 还没切（出题时补切）、`by_question` = 已按题
   * 导入、`by_page` = 按页导入。课件恒为 null。
   */
  exam_layout?: 'by_question' | 'by_page' | null
  /** 切出/导入的单元数：按题导入时报题数，按页导入时报页数 */
  exam_question_count?: number
  exam_page_count?: number
  /** 这本笔记本里这卷的分类结果（未归类比例高时详情页给一行提示） */
  exam_classified_count?: number
  exam_unclassified_count?: number
}

/** 单个笔记本详情（含文件列表） */
export interface NotebookDetail {
  notebook_id: string
  title: string
  created_at: string
  updated_at?: string | null
  last_message_at?: string | null
  file_count?: number
  message_count?: number
  is_pinned?: boolean
  is_archived?: boolean
  files: NotebookFile[]
}

/** PATCH /notebooks/{id} 的请求体：title / is_pinned / is_archived 至少给一个 */
export interface NotebookUpdate {
  title?: string
  is_pinned?: boolean
  is_archived?: boolean
}

export interface ListNotebooksResponse {
  notebooks: NotebookSummary[]
}

/** 后端摘要可能省略可空字段：读的时候统一补齐，界面只面对一种形状 */
function toSummary(data: Partial<NotebookSummary> & { notebook_id: string; title: string }): NotebookSummary {
  return {
    notebook_id: data.notebook_id,
    title: data.title,
    created_at: data.created_at ?? '',
    updated_at: data.updated_at ?? data.created_at ?? '',
    last_message_at: data.last_message_at ?? null,
    file_count: data.file_count ?? 0,
    message_count: data.message_count ?? 0,
    is_pinned: data.is_pinned ?? false,
    is_archived: data.is_archived ?? false,
  }
}

/** 契约：GET /notebooks —— 当前用户的笔记本，排序由后端决定 */
export async function listNotebooks(): Promise<NotebookSummary[]> {
  const { data } = await http.get<ListNotebooksResponse>('/notebooks')
  return (data.notebooks ?? []).map((item) => toSummary(item))
}

/** POST /notebooks —— 新建笔记本 */
export async function createNotebook(title: string): Promise<NotebookSummary> {
  const { data } = await http.post<NotebookSummary>('/notebooks', { title })
  return toSummary(data)
}

/** GET /notebooks/{notebook_id} —— 单个笔记本（含文件列表） */
export async function getNotebook(notebookId: string): Promise<NotebookDetail> {
  const { data } = await http.get<NotebookDetail>(
    `/notebooks/${encodeURIComponent(notebookId)}`,
  )
  return data
}

/**
 * PATCH /notebooks/{notebook_id} —— 改名 / 置顶 / 归档。
 *
 * 三个字段至少给一个（后端空 PATCH 按 422 拒绝）；返回更新后的笔记本摘要。
 * 标题为空或超过 200 字同样 422，前端不需要自己截断，把后端的文案展示出来即可。
 */
export async function updateNotebook(
  notebookId: string,
  patch: NotebookUpdate,
): Promise<NotebookSummary> {
  const { data } = await http.patch<NotebookSummary>(
    `/notebooks/${encodeURIComponent(notebookId)}`,
    patch,
  )
  return toSummary(data)
}

/** DELETE /notebooks/{notebook_id} → 204 */
export async function deleteNotebook(notebookId: string): Promise<void> {
  await http.delete(`/notebooks/${encodeURIComponent(notebookId)}`)
}
