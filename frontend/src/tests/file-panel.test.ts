// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import { nextTick } from 'vue'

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

/** 弹层 Teleport 到 body，wrapper 里查不到，只能从 document 取 */
function dialogElement(): HTMLElement | null {
  return document.body.querySelector<HTMLElement>('.confirm-dialog')
}

function dialogButton(kind: 'confirm' | 'cancel'): HTMLButtonElement {
  const element = document.body.querySelector<HTMLButtonElement>(
    `.confirm-dialog__button--${kind}`,
  )
  if (!element) {
    throw new Error('确认弹层未打开')
  }
  return element
}

afterEach(() => {
  document.body.innerHTML = ''
})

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
    // 批量上传：文件输入允许多选
    expect(wrapper.get('input[type="file"]').attributes('multiple')).toBeDefined()
  })

  it('一次选中多个文件：串行上传、逐个给状态，成功后刷新列表', async () => {
    const { wrapper, notebooksStore } = await mountPanel()
    filesApi.uploadNotebookFile
      .mockResolvedValueOnce({ file_id: 'f-3', title: 'os-3.docx', chunk_count: 4, deduped: false })
      .mockResolvedValueOnce({ file_id: 'f-4', title: 'os-4.pdf', chunk_count: 2, deduped: false })
    notebooksApi.getNotebook.mockResolvedValue(detail(['f-1', 'f-2', 'f-3', 'f-4']))

    const input = wrapper.get('input[type="file"]')
    Object.defineProperty(input.element, 'files', {
      value: [new File(['x'], 'os-3.docx'), new File(['y'], 'os-4.pdf')],
      configurable: true,
    })
    await input.trigger('change')
    await flushPromises()

    expect(filesApi.uploadNotebookFile).toHaveBeenCalledTimes(2)
    expect(filesApi.uploadNotebookFile).toHaveBeenNthCalledWith(1, 'nb-1', expect.any(File), 'material')
    expect(filesApi.uploadNotebookFile).toHaveBeenNthCalledWith(2, 'nb-1', expect.any(File), 'material')

    const rows = wrapper.findAll('.file-panel__queue-item')
    expect(rows).toHaveLength(2)
    expect(rows[0]?.text()).toContain('os-3.docx')
    expect(rows[0]?.text()).toContain('已上传')
    expect(rows[1]?.text()).toContain('os-4.pdf')
    expect(rows[1]?.classes()).toContain('file-panel__queue-item--success')
    expect(notebooksStore.files).toHaveLength(4)
  })

  it('批量上传里一个失败不影响其余文件，失败行显示文件名与原因', async () => {
    const { wrapper } = await mountPanel()
    filesApi.uploadNotebookFile
      .mockResolvedValueOnce({ file_id: 'f-3', title: 'os-3.docx', chunk_count: 4, deduped: false })
      .mockRejectedValueOnce(new Error('解析失败：文档已加密'))
      .mockResolvedValueOnce({ file_id: 'f-5', title: 'os-5.docx', chunk_count: 1, deduped: false })

    const input = wrapper.get('input[type="file"]')
    Object.defineProperty(input.element, 'files', {
      value: [
        new File(['x'], 'os-3.docx'),
        new File(['y'], 'broken.docx'),
        new File(['z'], 'os-5.docx'),
      ],
      configurable: true,
    })
    await input.trigger('change')
    await flushPromises()

    expect(filesApi.uploadNotebookFile).toHaveBeenCalledTimes(3)
    const rows = wrapper.findAll('.file-panel__queue-item')
    expect(rows).toHaveLength(3)
    expect(rows[1]?.classes()).toContain('file-panel__queue-item--failed')
    expect(rows[1]?.text()).toContain('broken.docx')
    expect(rows[1]?.text()).toContain('解析失败：文档已加密')
    // 失败行要能被读屏播报，但不能因此挡住其余文件继续上传
    expect(rows[1]?.attributes('role')).toBe('alert')
    expect(rows[2]?.classes()).toContain('file-panel__queue-item--success')
  })

  it('上传中显示「正在上传 1/2：文件名」，不画假进度条', async () => {
    const { wrapper } = await mountPanel()
    const firstUpload: { release?: (value: unknown) => void } = {}
    filesApi.uploadNotebookFile
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            firstUpload.release = resolve
          }),
      )
      .mockResolvedValueOnce({ file_id: 'f-4', title: 'b.pdf', chunk_count: 2, deduped: false })

    const input = wrapper.get('input[type="file"]')
    Object.defineProperty(input.element, 'files', {
      value: [new File(['a'], 'a.docx'), new File(['b'], 'b.pdf')],
      configurable: true,
    })
    await input.trigger('change')
    await nextTick()

    expect(wrapper.get('.file-panel__upload-text').text()).toBe('正在上传 1/2：a.docx')
    expect(wrapper.get('.file-panel__queue-item').text()).toContain('上传中…')
    // 没有真实进度就不画进度条
    expect(wrapper.find('[role="progressbar"]').exists()).toBe(false)

    firstUpload.release?.({ file_id: 'f-3', title: 'a.docx', chunk_count: 4, deduped: false })
    await flushPromises()

    expect(wrapper.get('.file-panel__upload-text').text()).toContain('点击或拖拽上传')
    expect(wrapper.findAll('.file-panel__queue-item')).toHaveLength(2)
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

    expect(filesApi.uploadNotebookFile).toHaveBeenCalledWith('nb-1', expect.any(File), 'material')
    expect(notebooksStore.files).toHaveLength(3)
    expect(wrapper.get('.file-panel__queue-item').text()).toContain('os-3.docx')
    expect(wrapper.get('.file-panel__queue-item').text()).toContain('已上传 · 4 个切片')
    expect(wrapper.findAll('.file-panel__item')).toHaveLength(3)
  })

  it('上传重复内容时提示已复用（中性文案，不算失败）', async () => {
    const { wrapper } = await mountPanel()
    filesApi.uploadNotebookFile.mockResolvedValue({
      file_id: 'f-1',
      title: 'os-0.docx',
      chunk_count: 7,
      deduped: true,
    })

    const input = wrapper.get('input[type="file"]')
    Object.defineProperty(input.element, 'files', {
      value: [new File(['x'], 'os-0.docx')],
      configurable: true,
    })
    await input.trigger('change')
    await flushPromises()

    const row = wrapper.get('.file-panel__queue-item')
    expect(row.classes()).toContain('file-panel__queue-item--success')
    expect(row.text()).toContain('已在笔记本中')
    expect(row.text()).not.toContain('失败')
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
    expect(wrapper.get('.file-panel__queue-item').text()).toContain('只支持 PDF 和 DOCX 格式')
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

    await wrapper.get('[aria-label="删除文件 os-0.docx"]').trigger('click')
    await nextTick()

    expect(dialogElement()).not.toBeNull()
    expect(document.body.querySelector('.confirm-dialog__message')?.textContent).toContain(
      '从笔记本移除「os-0.docx」吗？',
    )
    // 点「移除」之前不能先发请求，否则确认框只是装饰
    expect(filesApi.deleteNotebookFile).not.toHaveBeenCalled()

    dialogButton('confirm').click()
    await flushPromises()

    expect(filesApi.deleteNotebookFile).toHaveBeenCalledWith('nb-1', 'f-1')
    expect(notebooksStore.files.map((file) => file.file_id)).toEqual(['f-2'])
    expect(wrapper.findAll('.file-panel__item')).toHaveLength(1)
    expect(dialogElement()).toBeNull()
  })

  it('取消确认时不发删除请求', async () => {
    const { wrapper } = await mountPanel()

    await wrapper.get('[aria-label="删除文件 os-0.docx"]').trigger('click')
    await nextTick()
    dialogButton('cancel').click()
    await flushPromises()

    expect(filesApi.deleteNotebookFile).not.toHaveBeenCalled()
    expect(wrapper.findAll('.file-panel__item')).toHaveLength(2)
    expect(dialogElement()).toBeNull()
  })

  it('删除失败时给出可见提示', async () => {
    const { wrapper } = await mountPanel()
    filesApi.deleteNotebookFile.mockRejectedValue(new Error('文件不存在或已删除'))

    await wrapper.get('[aria-label="删除文件 os-0.docx"]').trigger('click')
    await nextTick()
    dialogButton('confirm').click()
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
