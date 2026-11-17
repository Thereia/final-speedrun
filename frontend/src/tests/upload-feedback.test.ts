// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { mount, type VueWrapper } from '@vue/test-utils'

const api = vi.hoisted(() => ({
  listDocuments: vi.fn(),
  uploadDocument: vi.fn(),
  deleteDocument: vi.fn(),
  searchDocuments: vi.fn(),
}))

vi.mock('../api/documents', () => api)

import UploadZone from '../components/DocumentPanel/UploadZone.vue'

describe('上传结果提示', () => {
  beforeEach(() => {
    localStorage.clear()
    setActivePinia(createPinia())
    vi.useFakeTimers()
    api.listDocuments.mockReset().mockResolvedValue({ documents: [], total: 0 })
    api.uploadDocument.mockReset()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  /** jsdom 里不能真的打开文件框，直接把文件塞给 input 再触发 change */
  async function chooseFile(wrapper: VueWrapper, file: File): Promise<void> {
    const input = wrapper.get('input[type="file"]')
    Object.defineProperty(input.element, 'files', {
      value: [file],
      configurable: true,
    })
    await input.trigger('change')
    // 上传 Promise 链（upload → fetchDocuments）走完
    await vi.advanceTimersByTimeAsync(0)
  }

  it('成功提示 4 秒后自动消失', async () => {
    api.uploadDocument.mockResolvedValue({ document_id: 'd1', title: '线性代数', chunks: 2 })

    const wrapper = mount(UploadZone)
    await chooseFile(wrapper, new File(['x'], '线性代数.pdf', { type: 'application/pdf' }))

    expect(wrapper.get('.upload-zone__feedback--success').text()).toContain('已上传：线性代数')

    await vi.advanceTimersByTimeAsync(3999)
    expect(wrapper.find('.upload-zone__feedback').exists()).toBe(true)

    await vi.advanceTimersByTimeAsync(1)
    expect(wrapper.find('.upload-zone__feedback').exists()).toBe(false)
  })

  it('失败提示同样 4 秒后自动消失', async () => {
    api.uploadDocument.mockRejectedValue(new Error('解析失败，请检查文件'))

    const wrapper = mount(UploadZone)
    await chooseFile(wrapper, new File(['x'], '线性代数.pdf', { type: 'application/pdf' }))

    expect(wrapper.get('.upload-zone__feedback--error').text()).toContain('解析失败')

    await vi.advanceTimersByTimeAsync(4000)
    expect(wrapper.find('.upload-zone__feedback').exists()).toBe(false)
  })

  it('组件卸载时清掉定时器，不再触发状态更新', async () => {
    api.uploadDocument.mockResolvedValue({ document_id: 'd1', title: '线性代数', chunks: 2 })

    const wrapper = mount(UploadZone)
    await chooseFile(wrapper, new File(['x'], '线性代数.pdf', { type: 'application/pdf' }))
    expect(wrapper.find('.upload-zone__feedback').exists()).toBe(true)

    wrapper.unmount()
    expect(vi.getTimerCount()).toBe(0)
  })
})
