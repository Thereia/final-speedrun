// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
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

function file(id: string, title: string, category: 'material' | 'exam' = 'material') {
  return {
    file_id: id,
    title,
    doc_type: title.endsWith('.pdf') ? 'pdf' : 'docx',
    chunk_count: category === 'exam' ? 0 : 3,
    added_at: '2026-11-17T08:10:00Z',
    category,
    is_enabled: true,
  }
}

function detail(files = [file('f-1', 'os-0.docx'), file('f-2', '试卷.pdf', 'exam')]): NotebookDetail {
  return {
    notebook_id: 'nb-1',
    title: '操作系统复习',
    created_at: '2026-11-17T08:00:00Z',
    files,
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
  await flushPromises()
  return { wrapper, notebooksStore, filesStore: useFilesStore() }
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

async function pickFile(wrapper: Awaited<ReturnType<typeof mountPanel>>['wrapper']): Promise<void> {
  const input = wrapper.get('input[type="file"]')
  const chosen = new File(['x'], '新课件.pdf', { type: 'application/pdf' })
  Object.defineProperty(input.element, 'files', { value: [chosen], configurable: true })
  await input.trigger('change')
  await flushPromises()
}

beforeEach(() => {
  localStorage.clear()
  vi.clearAllMocks()
  notebooksApi.getNotebook.mockResolvedValue(detail())
  filesApi.uploadNotebookFile.mockResolvedValue({
    file_id: 'f-3',
    title: '新课件.pdf',
    chunk_count: 5,
    deduped: false,
    category: 'material',
  })
  filesApi.deleteNotebookFile.mockResolvedValue(undefined)
  filesApi.setNotebookFileEnabled.mockResolvedValue(undefined)
})

afterEach(() => {
  document.body.innerHTML = ''
})

describe('资料面板', () => {
  it('按课件 / 试卷分组，试卷没有勾选框', async () => {
    const { wrapper } = await mountPanel()

    expect(wrapper.text()).toContain('课件')
    expect(wrapper.text()).toContain('向量检索')
    expect(wrapper.text()).toContain('试卷 / 作业')
    expect(wrapper.text()).toContain('按页读取')
    expect(wrapper.findAll('.file-panel__row')).toHaveLength(2)
    expect(wrapper.findAll('input[type="checkbox"]')).toHaveLength(1)
    expect(wrapper.text()).toContain('3 切片')
    expect(wrapper.text()).toContain('按页')
  })

  it('表头是「资料 + 数量 + 上传」，分组徽标按类别给', async () => {
    const { wrapper } = await mountPanel()

    const head = wrapper.get('.file-panel__head')
    expect(head.get('.file-panel__title').text()).toBe('资料')
    expect(head.get('.file-panel__count').text()).toBe('2')
    expect(head.get('.file-panel__upload').text()).toBe('上传')
    expect(wrapper.get('.file-panel__badge--v').text()).toBe('向量检索')
    expect(wrapper.get('.file-panel__badge--p').text()).toBe('按页读取')
  })

  it('空分组保留标题并给空态：只有课件时，试卷组显示空态', async () => {
    notebooksApi.getNotebook.mockResolvedValue(detail([file('f-1', 'os-0.docx')]))
    const { wrapper } = await mountPanel()

    expect(wrapper.findAll('.file-panel__row')).toHaveLength(1)
    expect(wrapper.text()).toContain('试卷 / 作业')
    const empties = wrapper.findAll('.file-panel__empty')
    expect(empties).toHaveLength(1)
    expect(empties[0].text()).toContain('还没有试卷 / 作业')
  })

  it('一个文件都没有时，课件与试卷两组各自给空态', async () => {
    notebooksApi.getNotebook.mockResolvedValue(detail([]))
    const { wrapper } = await mountPanel()

    expect(wrapper.findAll('.file-panel__row')).toHaveLength(0)
    const empties = wrapper.findAll('.file-panel__empty')
    expect(empties).toHaveLength(2)
    expect(empties[0].text()).toContain('还没有课件')
    expect(empties[1].text()).toContain('还没有试卷 / 作业')
  })

  it('试卷行只写「按页」，不编造页数', async () => {
    const { wrapper } = await mountPanel()

    const rows = wrapper.findAll('.file-panel__row')
    const examRow = rows[rows.length - 1]
    expect(examRow.get('.file-panel__meta').text()).toBe('按页')
    // 后端 files 表没有页数字段，任何「48 页」之类的数字都是假的
    expect(wrapper.text()).not.toMatch(/\d+\s*页/)
  })

  it('勾选框是自绘方框：原生 checkbox 藏进 label，外面套 14px 方框', async () => {
    const { wrapper } = await mountPanel()

    const label = wrapper.get('label.file-panel__check')
    expect(label.find('input[type="checkbox"]').exists()).toBe(true)
    expect(label.find('.file-panel__box').exists()).toBe(true)
  })

  it('上传菜单选「课件」后按 material 上传', async () => {
    const { wrapper } = await mountPanel()

    await wrapper.get('.file-panel__upload').trigger('click')
    const items = wrapper.findAll('.file-panel__menu-item')
    await items[0].trigger('click')
    await pickFile(wrapper)

    expect(filesApi.uploadNotebookFile).toHaveBeenCalledTimes(1)
    const [notebookId, , category] = filesApi.uploadNotebookFile.mock.calls[0]
    expect(notebookId).toBe('nb-1')
    expect(category).toBe('material')
  })

  it('上传菜单选「试卷」后按 exam 上传', async () => {
    const { wrapper } = await mountPanel()

    await wrapper.get('.file-panel__upload').trigger('click')
    const items = wrapper.findAll('.file-panel__menu-item')
    await items[1].trigger('click')
    await pickFile(wrapper)

    const [, , category] = filesApi.uploadNotebookFile.mock.calls[0]
    expect(category).toBe('exam')
  })

  it('勾选框只做启停，调 setNotebookFileEnabled', async () => {
    const { wrapper } = await mountPanel()

    const box = wrapper.get('input[type="checkbox"]')
    ;(box.element as HTMLInputElement).checked = false
    await box.trigger('change')
    await flushPromises()

    expect(filesApi.setNotebookFileEnabled).toHaveBeenCalledWith('nb-1', 'f-1', false)
  })

  it('移除要二次确认，取消不发请求', async () => {
    const { wrapper } = await mountPanel()

    await wrapper.findAll('.file-panel__remove')[0].trigger('click')
    dialogButton('cancel').click()
    await flushPromises()

    expect(filesApi.deleteNotebookFile).not.toHaveBeenCalled()
  })

  it('确认移除后列表更新', async () => {
    const { wrapper } = await mountPanel()
    notebooksApi.getNotebook.mockResolvedValue(detail([file('f-2', '试卷.pdf', 'exam')]))

    await wrapper.findAll('.file-panel__remove')[0].trigger('click')
    dialogButton('confirm').click()
    await flushPromises()

    expect(filesApi.deleteNotebookFile).toHaveBeenCalledWith('nb-1', 'f-1')
    expect(wrapper.findAll('.file-panel__row')).toHaveLength(1)
  })

  it('删除失败给出可见提示', async () => {
    const { wrapper } = await mountPanel()
    filesApi.deleteNotebookFile.mockRejectedValue(new Error('删不掉'))

    await wrapper.findAll('.file-panel__remove')[0].trigger('click')
    dialogButton('confirm').click()
    await flushPromises()

    expect(wrapper.text()).toContain('删不掉')
  })
})
