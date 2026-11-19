// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

/**
 * 只测纯逻辑：文件下载用 mock 替掉，不碰网络。
 * jsdom 没有实现 URL.createObjectURL / revokeObjectURL，这里挂替身。
 */
const filesApi = vi.hoisted(() => ({ downloadFileBlob: vi.fn() }))

vi.mock('../api/files', () => filesApi)

import { openPdfAt } from '../lib/open-pdf'

const PDF_BLOB = new Blob(['%PDF-1.7'], { type: 'application/pdf' })

describe('打开 PDF 原文', () => {
  let createObjectURL: ReturnType<typeof vi.fn>
  let revokeObjectURL: ReturnType<typeof vi.fn>

  /** window.open 的替身：jsdom 里调用它会打 "Not implemented" 噪音，也方便断言地址 */
  function openSpy() {
    return vi.mocked(window.open)
  }

  beforeEach(() => {
    vi.useFakeTimers()
    filesApi.downloadFileBlob.mockReset()
    filesApi.downloadFileBlob.mockResolvedValue(PDF_BLOB)

    createObjectURL = vi.fn(() => 'blob:mock-pdf')
    revokeObjectURL = vi.fn()
    Object.defineProperty(URL, 'createObjectURL', { configurable: true, value: createObjectURL })
    Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, value: revokeObjectURL })

    vi.spyOn(window, 'open').mockReturnValue(null)
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
    // 去掉挂上去的替身，别串到别的测试
    delete (URL as unknown as Record<string, unknown>).createObjectURL
    delete (URL as unknown as Record<string, unknown>).revokeObjectURL
  })

  it('page=2 时地址带 #page=2，并返回 true', async () => {
    await expect(openPdfAt('nb-1', 'f-1', 2)).resolves.toBe(true)

    expect(filesApi.downloadFileBlob).toHaveBeenCalledWith('nb-1', 'f-1')
    expect(createObjectURL).toHaveBeenCalledWith(PDF_BLOB)
    expect(openSpy()).toHaveBeenCalledWith('blob:mock-pdf#page=2', '_blank', 'noopener')
  })

  const invalidPages: Array<{ label: string; page: number | null | undefined }> = [
    { label: 'null', page: null },
    { label: 'undefined', page: undefined },
    { label: '0', page: 0 },
    { label: '负数', page: -1 },
    { label: '小数', page: 2.5 },
  ]

  for (const { label, page } of invalidPages) {
    it(`page 为 ${label} 时不带页码片段`, async () => {
      await openPdfAt('nb-1', 'f-1', page)

      expect(openSpy()).toHaveBeenCalledWith('blob:mock-pdf', '_blank', 'noopener')
    })
  }

  it('打开成功后延迟 60 秒才 revoke blob URL', async () => {
    await openPdfAt('nb-1', 'f-1', 1)

    // 新标签页还在读文件，不能立刻 revoke
    expect(revokeObjectURL).not.toHaveBeenCalled()

    vi.advanceTimersByTime(60_000)
    expect(revokeObjectURL).toHaveBeenCalledWith('blob:mock-pdf')
  })

  it('取文件失败时不打开任何窗口，错误原样抛给调用方', async () => {
    const failure = new Error('文件不存在')
    filesApi.downloadFileBlob.mockRejectedValue(failure)

    await expect(openPdfAt('nb-1', 'missing', 1)).rejects.toBe(failure)

    expect(openSpy()).not.toHaveBeenCalled()
    expect(createObjectURL).not.toHaveBeenCalled()
    expect(revokeObjectURL).not.toHaveBeenCalled()
  })

  it('window.open 返回 null（弹窗被拦截）仍返回 true，不据此判断失败', async () => {
    openSpy().mockReturnValue(null)

    await expect(openPdfAt('nb-1', 'f-1', 3)).resolves.toBe(true)
    expect(openSpy()).toHaveBeenCalledTimes(1)
  })
})
