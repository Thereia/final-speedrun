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
  renameNotebook,
} from '../api/notebooks'

describe('notebooks api', () => {
  beforeEach(() => {
    httpMock.get.mockReset()
    httpMock.post.mockReset()
    httpMock.patch.mockReset()
    httpMock.delete.mockReset()
  })

  it('listNotebooks 走 GET /notebooks', async () => {
    const notebooks = [
      {
        notebook_id: 'nb-1',
        title: '操作系统复习',
        created_at: '2026-11-17T08:00:00Z',
        updated_at: '2026-11-17T09:00:00Z',
        file_count: 3,
      },
    ]
    httpMock.get.mockResolvedValue({ data: { notebooks } })

    await expect(listNotebooks()).resolves.toEqual(notebooks)
    expect(httpMock.get).toHaveBeenCalledWith('/notebooks')
  })

  it('createNotebook 走 POST /notebooks，缺 updated_at 时用 created_at 兜底', async () => {
    httpMock.post.mockResolvedValue({
      data: {
        notebook_id: 'nb-2',
        title: '数据结构',
        created_at: '2026-11-17T10:00:00Z',
        file_count: 0,
      },
    })

    await expect(createNotebook('数据结构')).resolves.toEqual({
      notebook_id: 'nb-2',
      title: '数据结构',
      created_at: '2026-11-17T10:00:00Z',
      updated_at: '2026-11-17T10:00:00Z',
      file_count: 0,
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

  it('renameNotebook 走 PATCH /notebooks/{id}', async () => {
    httpMock.patch.mockResolvedValue({
      data: { notebook_id: 'nb-1', title: '新名字', updated_at: '2026-11-17T12:00:00Z' },
    })

    await expect(renameNotebook('nb-1', '新名字')).resolves.toEqual({
      notebook_id: 'nb-1',
      title: '新名字',
      updated_at: '2026-11-17T12:00:00Z',
    })
    expect(httpMock.patch).toHaveBeenCalledWith('/notebooks/nb-1', { title: '新名字' })
  })

  it('deleteNotebook 走 DELETE /notebooks/{id}', async () => {
    httpMock.delete.mockResolvedValue({ data: undefined })

    await deleteNotebook('nb-1')

    expect(httpMock.delete).toHaveBeenCalledWith('/notebooks/nb-1')
  })
})
