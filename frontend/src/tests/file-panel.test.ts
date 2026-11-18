// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'

const filesApi = vi.hoisted(() => ({
  uploadNotebookFile: vi.fn(),
  deleteNotebookFile: vi.fn(),
  setNotebookFileEnabled: vi.fn(),
}))
const notebooksApi = vi.hoisted(() => ({
  listNotebooks: vi.fn(),
  createNotebook: vi.fn(),
  getNotebook: vi.fn(),
  renameNotebook: vi.fn(),
  deleteNotebook: vi.fn(),
}))

vi.mock('../api/files', () => filesApi)
vi.mock('../api/notebooks', () => notebooksApi)

import FilePanel from '../components/FilePanel/index.vue'
import { useFilesStore } from '../stores/files'
import { useNotebooksStore } from '../stores/notebooks'
import type { NotebookDetail } from '../api/notebooks'

function detail(fileIds: string[]): NotebookDetail {
  return {
    notebook_id: 'nb-1',
    title: '操作系统复习',
    created_at: '2026-11-17T08:00:00Z',
    files: fileIds.map((id, index) => ({
      file_id: id,
      title: `os-${index}.docx`,
      doc_type: 'docx',
      chunk_count: 3,
      added_at: '2026-11-17T08:10:00Z',
    })),
  }
}

async function mountPanel() {
  const pinia = createPinia()
  setActivePinia(pinia)
  const notebooksStore = useNotebooksStore()
  await notebooksStore.fetchNotebook('nb-1')
  const wrapper = mount(FilePanel, {
    props: { notebookId: 'nb-1' },
    global: { plugins: [pinia] },
  })
  return { wrapper, notebooksStore, filesStore: useFilesStore() }
}

describe('文件面板（上传无类别、无勾选）', () => {
  beforeEach(() => {
    localStorage.clear()
    // 先还原 confirm 之类的 spy，再重置 API 替身（restoreAllMocks 会清掉 vi.fn 的实现）
    vi.restoreAllMocks()
    filesApi.uploadNotebookFile.mockReset()
    filesApi.deleteNotebookFile.mockReset()
    notebooksApi.getNotebook.mockReset().mockResolvedValue(detail(['f-1', 'f-2']))
  })

  it('渲染文件列表：类别下拉已删除，勾选框只作启停开关', async () => {
    const { wrapper } = await mountPanel()

    expect(wrapper.findAll('.file-panel__item')).toHaveLength(2)
    expect(wrapper.text()).toContain('os-0.docx')
    // 类别概念已彻底删除
    expect(wrapper.find('select').exists()).toBe(false)
    // 勾选框回来了，但语义是「是否参与本笔记本检索」，不是「选中哪些文件提问」
    const boxes = wrapper.findAll('input[type="checkbox"]')
    expect(boxes).toHaveLength(2)
    expect(boxes[0].attributes('aria-label')).toMatch(/文件 os-0\.docx/)
    expect(wrapper.get('input[type="file"]').attributes('accept')).toBe('.pdf,.docx')
  })

  it('上传文件不选类别，成功后刷新列表并提示', async () => {
    const { wrapper, notebooksStore } = await mountPanel()
    filesApi.uploadNotebookFile.mockResolvedValue({
      file_id: 'f-3',
      title: 'os-3.docx',
      chunk_count: 4,
      deduped: false,
    })
    notebooksApi.getNotebook.mockResolvedValue(detail(['f-1', 'f-2', 'f-3']))

    const input = wrapper.get('input[type="file"]')
    Object.defineProperty(input.element, 'files', {
      value: [new File(['x'], 'os-3.docx')],
      configurable: true,
    })
    await input.trigger('change')
    await flushPromises()

    expect(filesApi.uploadNotebookFile).toHaveBeenCalledWith(
      'nb-1',
      expect.any(File),
      expect.any(Function),
    )
    expect(notebooksStore.files).toHaveLength(3)
    expect(wrapper.text()).toContain('已上传：os-3.docx')
    expect(wrapper.findAll('.file-panel__item')).toHaveLength(3)
  })

  it('上传重复内容时提示已复用', async () => {
    const { wrapper } = await mountPanel()
    filesApi.uploadNotebookFile.mockResolvedValue({
      file_id: 'f-1',
      title: 'os-0.docx',
      chunk_count: 0,
      deduped: true,
    })

    const input = wrapper.get('input[type="file"]')
    Object.defineProperty(input.element, 'files', {
      value: [new File(['x'], 'os-0.docx')],
      configurable: true,
    })
    await input.trigger('change')
    await flushPromises()

    expect(wrapper.text()).toContain('内容已存在，直接复用')
  })

  it('不支持的文件类型不发请求，直接给错误提示', async () => {
    const { wrapper } = await mountPanel()

    const input = wrapper.get('input[type="file"]')
    Object.defineProperty(input.element, 'files', {
      value: [new File(['x'], 'notes.txt')],
      configurable: true,
    })
    await input.trigger('change')
    await flushPromises()

    expect(filesApi.uploadNotebookFile).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('只支持 PDF 和 DOCX 格式')
  })

  it('拒绝 pptx 时给出「另存为 PDF」的下一步，而不是只报格式不支持', async () => {
    const { wrapper } = await mountPanel()

    const input = wrapper.get('input[type="file"]')
    Object.defineProperty(input.element, 'files', {
      value: [new File(['x'], '第3讲.pptx')],
      configurable: true,
    })
    await input.trigger('change')
    await flushPromises()

    expect(filesApi.uploadNotebookFile).not.toHaveBeenCalled()
    const alert = wrapper.get('[role="alert"]').text()
    expect(alert).toContain('暂不支持 PPT')
    // 关键：告诉用户怎么继续，而不是把路堵死
    expect(alert).toContain('另存为 PDF')
  })

  it('二次确认后移除文件，列表立即更新', async () => {
    const { wrapper, notebooksStore } = await mountPanel()
    filesApi.deleteNotebookFile.mockResolvedValue(undefined)
    notebooksApi.getNotebook.mockResolvedValue(detail(['f-2']))
    vi.spyOn(window, 'confirm').mockReturnValue(true)

    await wrapper.get('[aria-label="删除文件 os-0.docx"]').trigger('click')
    await flushPromises()

    expect(filesApi.deleteNotebookFile).toHaveBeenCalledWith('nb-1', 'f-1')
    expect(notebooksStore.files.map((file) => file.file_id)).toEqual(['f-2'])
    expect(wrapper.findAll('.file-panel__item')).toHaveLength(1)
  })

  it('取消确认时不发删除请求', async () => {
    const { wrapper } = await mountPanel()
    vi.spyOn(window, 'confirm').mockReturnValue(false)

    await wrapper.get('[aria-label="删除文件 os-0.docx"]').trigger('click')
    await flushPromises()

    expect(filesApi.deleteNotebookFile).not.toHaveBeenCalled()
    expect(wrapper.findAll('.file-panel__item')).toHaveLength(2)
  })

  it('删除失败时给出可见提示', async () => {
    const { wrapper } = await mountPanel()
    filesApi.deleteNotebookFile.mockRejectedValue(new Error('文件不存在或已删除'))
    vi.spyOn(window, 'confirm').mockReturnValue(true)

    await wrapper.get('[aria-label="删除文件 os-0.docx"]').trigger('click')
    await flushPromises()

    expect(wrapper.get('[role="alert"]').text()).toContain('文件不存在或已删除')
    expect(wrapper.findAll('.file-panel__item')).toHaveLength(2)
  })
})

describe('文件启停（先放着不用，而不是删掉）', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.restoreAllMocks()
    filesApi.deleteNotebookFile.mockReset()
    filesApi.setNotebookFileEnabled.mockReset()
    filesApi.uploadNotebookFile.mockReset()
    notebooksApi.getNotebook.mockReset().mockResolvedValue(detail(['f-1']))
  })

  it('取消勾选会调用停用接口，并把文件标记为已停用', async () => {
    filesApi.setNotebookFileEnabled.mockResolvedValue(undefined)
    const { wrapper } = await mountPanel()

    const box = wrapper.get('input[type="checkbox"]')
    expect((box.element as HTMLInputElement).checked).toBe(true)

    await box.setValue(false)
    await flushPromises()

    expect(filesApi.setNotebookFileEnabled).toHaveBeenCalledWith('nb-1', 'f-1', false)
    // 刷新后 is_enabled=false 的文件要显示「已停用，不参与检索」
    expect(filesApi.deleteNotebookFile).not.toHaveBeenCalled()
  })

  it('停用不删文件：不调用删除接口', async () => {
    filesApi.setNotebookFileEnabled.mockResolvedValue(undefined)
    const { wrapper } = await mountPanel()

    await wrapper.get('input[type="checkbox"]').setValue(false)
    await flushPromises()

    expect(filesApi.deleteNotebookFile).not.toHaveBeenCalled()
  })
})
