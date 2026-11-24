// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'

const httpMock = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  patch: vi.fn(),
  delete: vi.fn(),
}))

vi.mock('../api/index', () => ({ default: httpMock }))

import {
  createNotebook,
  deleteNotebook,
  getNotebook,
  listNotebooks,
  updateNotebook,
} from '../api/notebooks'

const SUMMARY = {
  notebook_id: 'nb-1',
  title: '操作系统复习',
  created_at: '2026-11-17T08:00:00Z',
  updated_at: '2026-11-17T09:00:00Z',
  last_message_at: '2026-11-17T09:30:00Z',
  file_count: 3,
  message_count: 6,
  is_pinned: false,
  is_archived: false,
}

describe('notebooks api', () => {
  beforeEach(() => {
    httpMock.get.mockReset()
    httpMock.post.mockReset()
    httpMock.patch.mockReset()
    httpMock.delete.mockReset()
  })

  it('listNotebooks 走 GET /notebooks，并补齐新字段', async () => {
    httpMock.get.mockResolvedValue({ data: { notebooks: [SUMMARY] } })

    await expect(listNotebooks()).resolves.toEqual([SUMMARY])
    expect(httpMock.get).toHaveBeenCalledWith('/notebooks')
  })

  it('列表缺字段时给出安全默认值（老数据不把界面打崩）', async () => {
    httpMock.get.mockResolvedValue({
      data: {
        notebooks: [
          {
            notebook_id: 'nb-1',
            title: '操作系统复习',
            created_at: '2026-11-17T08:00:00Z',
            file_count: 0,
          },
        ],
      },
    })

    await expect(listNotebooks()).resolves.toEqual([
      {
        notebook_id: 'nb-1',
        title: '操作系统复习',
        created_at: '2026-11-17T08:00:00Z',
        updated_at: '2026-11-17T08:00:00Z',
        last_message_at: null,
        file_count: 0,
        message_count: 0,
        is_pinned: false,
        is_archived: false,
      },
    ])
  })

  it('createNotebook 走 POST /notebooks，缺 updated_at 时用 created_at 兜底', async () => {
    httpMock.post.mockResolvedValue({
      data: {
        notebook_id: 'nb-2',
        title: '数据结构',
        created_at: '2026-11-17T10:00:00Z',
        file_count: 0,
        message_count: 0,
        last_message_at: null,
        is_pinned: false,
        is_archived: false,
      },
    })

    await expect(createNotebook('数据结构')).resolves.toEqual({
      notebook_id: 'nb-2',
      title: '数据结构',
      created_at: '2026-11-17T10:00:00Z',
      updated_at: '2026-11-17T10:00:00Z',
      last_message_at: null,
      file_count: 0,
      message_count: 0,
      is_pinned: false,
      is_archived: false,
    })
    expect(httpMock.post).toHaveBeenCalledWith('/notebooks', { title: '数据结构' })
  })

  it('getNotebook 走 GET /notebooks/{id}', async () => {
    const detail = {
      notebook_id: 'nb-1',
      title: '操作系统复习',
      created_at: '2026-11-17T08:00:00Z',
      files: [
        {
          file_id: 'f-1',
          title: 'os-ch3.docx',
          doc_type: 'docx',
          chunk_count: 3,
          added_at: '2026-11-17T08:10:00Z',
        },
      ],
    }
    httpMock.get.mockResolvedValue({ data: detail })

    await expect(getNotebook('nb-1')).resolves.toEqual(detail)
    expect(httpMock.get).toHaveBeenCalledWith('/notebooks/nb-1')
  })

  it('updateNotebook 走 PATCH /notebooks/{id}，接受 title / is_pinned / is_archived', async () => {
    httpMock.patch.mockResolvedValue({
      data: { ...SUMMARY, title: '新名字', is_pinned: true, is_archived: true },
    })

    await expect(
      updateNotebook('nb-1', { title: '新名字', is_pinned: true, is_archived: true }),
    ).resolves.toEqual({
      ...SUMMARY,
      title: '新名字',
      is_pinned: true,
      is_archived: true,
    })
    expect(httpMock.patch).toHaveBeenCalledWith('/notebooks/nb-1', {
      title: '新名字',
      is_pinned: true,
      is_archived: true,
    })
  })

  it('deleteNotebook 走 DELETE /notebooks/{id}', async () => {
    httpMock.delete.mockResolvedValue({ data: undefined })

    await deleteNotebook('nb-1')

    expect(httpMock.delete).toHaveBeenCalledWith('/notebooks/nb-1')
  })
})
