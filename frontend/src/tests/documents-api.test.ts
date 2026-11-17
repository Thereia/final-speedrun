// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'

/**
 * 直接验证 api/documents.ts 的请求形态：
 * 身份由后端从 JWT 取，前端不再传 user_id。
 */
const httpMock = vi.hoisted(() => ({
  get: vi.fn().mockResolvedValue({ data: {} }),
  post: vi.fn().mockResolvedValue({ data: {} }),
  delete: vi.fn().mockResolvedValue({ data: {} }),
}))

vi.mock('../api/index', () => ({ default: httpMock, AUTH_LOGOUT_EVENT: 'auth:logout' }))

import { deleteDocument, listDocuments, uploadDocument } from '../api/documents'

describe('documents api', () => {
  beforeEach(() => {
    httpMock.get.mockClear()
    httpMock.post.mockClear()
    httpMock.delete.mockClear()
  })

  it('列表请求只带 category，不带 user_id', async () => {
    await listDocuments('课件')

    expect(httpMock.get).toHaveBeenCalledWith('/documents/list', {
      params: { category: '课件' },
    })
    const params = httpMock.get.mock.calls[0]?.[1]?.params as Record<string, unknown>
    expect(params).not.toHaveProperty('user_id')
  })

  it('上传请求只带 category，不带 user_id', async () => {
    await uploadDocument(new File(['x'], 'a.pdf'))

    const config = httpMock.post.mock.calls[0]?.[2] as { params: Record<string, unknown> }
    expect(config.params).toEqual({ category: undefined })
    expect(config.params).not.toHaveProperty('user_id')
  })

  it('删除走 DELETE /documents/{documentId}', async () => {
    await deleteDocument('doc-1')

    expect(httpMock.delete).toHaveBeenCalledWith('/documents/doc-1')
  })
})
