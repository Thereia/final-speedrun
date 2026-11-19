// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'

const httpMock = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  patch: vi.fn(),
  delete: vi.fn(),
}))

vi.mock('../api/index', () => ({ default: httpMock }))

import { deleteNotebookFile, downloadFileBlob, uploadNotebookFile } from '../api/files'

describe('notebook files api', () => {
  beforeEach(() => {
    httpMock.get.mockReset()
    httpMock.post.mockReset()
    httpMock.delete.mockReset()
  })

  it('上传走 POST /notebooks/{id}/files，multipart 字段名 file，没有 category 参数', async () => {
    const response = { file_id: 'f-1', title: 'os.docx', chunk_count: 3, deduped: false }
    httpMock.post.mockResolvedValue({ data: response })

    const file = new File(['x'], 'os.docx')
    await expect(uploadNotebookFile('nb-1', file)).resolves.toEqual(response)

    const [url, body, config] = httpMock.post.mock.calls[0] as [
      string,
      FormData,
      { params?: unknown },
    ]
    expect(url).toBe('/notebooks/nb-1/files')
    expect(body).toBeInstanceOf(FormData)
    expect(body.get('file')).toBeTruthy()
    // 旧接口的 category 参数必须彻底消失
    expect(config.params).toBeUndefined()
  })

  it('上传转发 0-100 进度', async () => {
    httpMock.post.mockImplementation((_url, _body, config) => {
      config.onUploadProgress?.({ loaded: 50, total: 100 })
      return Promise.resolve({ data: { file_id: 'f-1', title: 'os.docx', chunk_count: 3, deduped: false } })
    })
    const onProgress = vi.fn()

    await uploadNotebookFile('nb-1', new File(['x'], 'os.docx'), onProgress)

    expect(onProgress).toHaveBeenCalledWith(50)
  })

  it('取原文件走 GET /notebooks/{id}/files/{file_id}/raw，responseType 为 blob', async () => {
    const blob = new Blob(['%PDF-1.7'], { type: 'application/pdf' })
    httpMock.get.mockResolvedValue({ data: blob })

    await expect(downloadFileBlob('nb-1', 'f-3')).resolves.toBe(blob)

    expect(httpMock.get).toHaveBeenCalledWith('/notebooks/nb-1/files/f-3/raw', {
      responseType: 'blob',
    })
  })

  it('删除走 DELETE /notebooks/{id}/files/{file_id}', async () => {
    httpMock.delete.mockResolvedValue({ data: undefined })

    await deleteNotebookFile('nb-1', 'f-2')

    expect(httpMock.delete).toHaveBeenCalledWith('/notebooks/nb-1/files/f-2')
  })
})
