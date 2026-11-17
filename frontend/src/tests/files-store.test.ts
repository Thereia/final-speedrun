// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

const filesApi = vi.hoisted(() => ({
  uploadNotebookFile: vi.fn(),
  deleteNotebookFile: vi.fn(),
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

describe('files store', () => {
  beforeEach(() => {
    localStorage.clear()
    setActivePinia(createPinia())
    filesApi.uploadNotebookFile.mockReset()
    filesApi.deleteNotebookFile.mockReset()
    notebooksApi.getNotebook.mockReset().mockResolvedValue(detail([]))
  })

  it('上传成功后重新拉详情，文件出现在列表里', async () => {
    filesApi.uploadNotebookFile.mockResolvedValue({
      file_id: 'f-1',
      title: 'os-ch3.docx',
      chunk_count: 3,
      deduped: false,
    })
    notebooksApi.getNotebook.mockResolvedValue(detail(['f-1']))

    const store = useFilesStore()
    const result = await store.upload('nb-1', new File(['x'], 'os-ch3.docx'))

    expect(filesApi.uploadNotebookFile).toHaveBeenCalledWith(
      'nb-1',
      expect.any(File),
      expect.any(Function),
    )
    expect(result?.file_id).toBe('f-1')
    expect(store.files.map((file) => file.file_id)).toEqual(['f-1'])
    expect(store.isUploading).toBe(false)
    expect(store.errorMessage).toBeNull()
  })

  it('上传失败时给出可读文案且保留现有列表', async () => {
    filesApi.uploadNotebookFile.mockRejectedValue(new Error('只支持 PDF 和 DOCX 格式'))
    const notebooksStore = useNotebooksStore()
    notebooksStore.currentNotebook = detail(['f-old'])
    notebooksStore.currentNotebookId = 'nb-1'

    const store = useFilesStore()
    const result = await store.upload('nb-1', new File(['x'], 'bad.txt'))

    expect(result).toBeNull()
    expect(store.errorMessage).toBe('只支持 PDF 和 DOCX 格式')
    expect(store.files.map((file) => file.file_id)).toEqual(['f-old'])
  })

  it('deduped=true 时照常返回（由界面提示内容已存在）', async () => {
    filesApi.uploadNotebookFile.mockResolvedValue({
      file_id: 'f-1',
      title: 'os-ch3.docx',
      chunk_count: 0,
      deduped: true,
    })

    const store = useFilesStore()
    const result = await store.upload('nb-1', new File(['x'], 'os-ch3.docx'))

    expect(result?.deduped).toBe(true)
  })

  it('删除成功后列表立即更新（重新拉详情后的结果）', async () => {
    const notebooksStore = useNotebooksStore()
    notebooksStore.currentNotebook = detail(['f-1', 'f-2'])
    notebooksStore.currentNotebookId = 'nb-1'
    filesApi.deleteNotebookFile.mockResolvedValue(undefined)
    notebooksApi.getNotebook.mockResolvedValue(detail(['f-2']))

    const store = useFilesStore()
    await expect(store.remove('nb-1', 'f-1')).resolves.toBe(true)

    expect(filesApi.deleteNotebookFile).toHaveBeenCalledWith('nb-1', 'f-1')
    expect(store.files.map((file) => file.file_id)).toEqual(['f-2'])
    expect(store.deletingFileId).toBeNull()
  })

  it('删除失败时保留列表并记录错误', async () => {
    const notebooksStore = useNotebooksStore()
    notebooksStore.currentNotebook = detail(['f-1'])
    notebooksStore.currentNotebookId = 'nb-1'
    filesApi.deleteNotebookFile.mockRejectedValue(new Error('文件不存在或已删除'))

    const store = useFilesStore()
    await expect(store.remove('nb-1', 'f-1')).resolves.toBe(false)

    expect(store.files).toHaveLength(1)
    expect(store.errorMessage).toBe('文件不存在或已删除')
    expect(store.deletingFileId).toBeNull()
  })
})
