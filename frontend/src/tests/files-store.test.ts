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

function uploaded(fileId: string, title: string, chunkCount = 3) {
  return { file_id: fileId, title, chunk_count: chunkCount, deduped: false }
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
    filesApi.uploadNotebookFile.mockResolvedValue(uploaded('f-1', 'os-ch3.docx'))
    notebooksApi.getNotebook.mockResolvedValue(detail(['f-1']))

    const store = useFilesStore()
    const tasks = await store.uploadMany('nb-1', [new File(['x'], 'os-ch3.docx')])

    expect(filesApi.uploadNotebookFile).toHaveBeenCalledWith('nb-1', expect.any(File), 'material')
    expect(tasks).toHaveLength(1)
    expect(tasks[0]?.status).toBe('success')
    expect(tasks[0]?.message).toContain('已上传')
    expect(store.files.map((file) => file.file_id)).toEqual(['f-1'])
    expect(store.isUploading).toBe(false)
    expect(store.uploadCurrent).toBeNull()
    expect(store.errorMessage).toBeNull()
  })

  it('串行上传：同一时刻只有一个请求在飞，且按选择顺序处理', async () => {
    const order: string[] = []
    let inFlight = 0
    let maxInFlight = 0
    filesApi.uploadNotebookFile.mockImplementation(async (_nb: string, file: File) => {
      inFlight += 1
      maxInFlight = Math.max(maxInFlight, inFlight)
      order.push(file.name)
      await Promise.resolve()
      inFlight -= 1
      return uploaded(`f-${file.name}`, file.name)
    })

    const store = useFilesStore()
    const tasks = await store.uploadMany('nb-1', [
      new File(['a'], 'a.docx'),
      new File(['b'], 'b.pdf'),
      new File(['c'], 'c.docx'),
    ])

    expect(maxInFlight).toBe(1)
    expect(order).toEqual(['a.docx', 'b.pdf', 'c.docx'])
    expect(tasks.map((task) => task.status)).toEqual(['success', 'success', 'success'])
  })

  it('一个文件失败不影响其余文件：失败行带文件名与原因', async () => {
    filesApi.uploadNotebookFile
      .mockResolvedValueOnce(uploaded('f-1', 'a.docx'))
      .mockRejectedValueOnce(new Error('解析失败：文件已损坏'))
      .mockResolvedValueOnce(uploaded('f-3', 'c.pdf'))

    const store = useFilesStore()
    const tasks = await store.uploadMany('nb-1', [
      new File(['a'], 'a.docx'),
      new File(['b'], 'b.pdf'),
      new File(['c'], 'c.pdf'),
    ])

    expect(filesApi.uploadNotebookFile).toHaveBeenCalledTimes(3)
    expect(tasks.map((task) => task.status)).toEqual(['success', 'failed', 'success'])
    expect(tasks[1]?.name).toBe('b.pdf')
    expect(tasks[1]?.message).toContain('失败')
    expect(tasks[1]?.message).toContain('解析失败：文件已损坏')
    // 失败不在全局错误里重复一遍（逐文件展示）
    expect(store.errorMessage).toBeNull()
  })

  it('不支持的格式不发请求，直接标失败并继续后面的文件', async () => {
    filesApi.uploadNotebookFile.mockResolvedValue(uploaded('f-2', 'b.docx'))

    const store = useFilesStore()
    const tasks = await store.uploadMany('nb-1', [
      new File(['a'], 'notes.rtf'),
      new File(['b'], 'b.docx'),
    ])

    expect(filesApi.uploadNotebookFile).toHaveBeenCalledTimes(1)
    expect(tasks[0]?.status).toBe('failed')
    expect(tasks[0]?.message).toContain('只支持 PDF、DOCX、Markdown')
    expect(tasks[1]?.status).toBe('success')
  })

  it('.md / .txt 现在会真的发给后端（无结构也要能进知识库）', async () => {
    filesApi.uploadNotebookFile.mockResolvedValue(uploaded('f-1', 'notes.md'))

    const store = useFilesStore()
    const tasks = await store.uploadMany('nb-1', [
      new File(['a'], 'notes.md'),
      new File(['b'], 'notes.txt'),
    ])

    expect(filesApi.uploadNotebookFile).toHaveBeenCalledTimes(2)
    expect(tasks.map((task) => task.status)).toEqual(['success', 'success'])
  })

  it('PPT 拒绝时给出「另存为 PDF」的下一步', async () => {
    const store = useFilesStore()
    const tasks = await store.uploadMany('nb-1', [new File(['a'], '第3讲.pptx')])

    expect(filesApi.uploadNotebookFile).not.toHaveBeenCalled()
    expect(tasks[0]?.message).toContain('暂不支持 PPT')
    expect(tasks[0]?.message).toContain('另存为 PDF')
  })

  it('去重命中是成功路径：给「已在笔记本中」而不是报错', async () => {
    filesApi.uploadNotebookFile.mockResolvedValue({
      file_id: 'f-1',
      title: 'os-ch3.docx',
      chunk_count: 7,
      deduped: true,
    })

    const store = useFilesStore()
    const tasks = await store.uploadMany('nb-1', [new File(['x'], 'os-ch3.docx')])

    expect(tasks[0]?.status).toBe('success')
    expect(tasks[0]?.message).toContain('已在笔记本中')
    expect(tasks[0]?.message).not.toContain('失败')
  })

  it('上传过程中能看到「第几个 / 共几个 / 当前文件名」', async () => {
    const firstUpload: { release?: (value: unknown) => void } = {}
    filesApi.uploadNotebookFile
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            firstUpload.release = resolve
          }),
      )
      .mockResolvedValueOnce(uploaded('f-2', 'b.pdf'))

    const store = useFilesStore()
    const running = store.uploadMany('nb-1', [
      new File(['a'], 'a.docx'),
      new File(['b'], 'b.pdf'),
    ])
    await Promise.resolve()

    expect(store.uploadCurrent).toEqual({ index: 1, total: 2, name: 'a.docx' })
    expect(store.uploadTasks.map((task) => task.status)).toEqual(['uploading', 'pending'])
    expect(store.uploadTasks[1]?.message).toBe('等待中')

    firstUpload.release?.(uploaded('f-1', 'a.docx'))
    await running

    expect(store.uploadTasks.map((task) => task.status)).toEqual(['success', 'success'])
  })

  it('全部成功时刷新一次详情；全失败就不刷新', async () => {
    filesApi.uploadNotebookFile.mockResolvedValue(uploaded('f-1', 'a.docx'))
    const store = useFilesStore()
    await store.uploadMany('nb-1', [new File(['a'], 'a.docx'), new File(['b'], 'b.docx')])
    expect(notebooksApi.getNotebook).toHaveBeenCalledTimes(1)

    notebooksApi.getNotebook.mockClear()
    filesApi.uploadNotebookFile.mockRejectedValue(new Error('上传失败'))
    await store.uploadMany('nb-1', [new File(['c'], 'c.docx')])
    expect(notebooksApi.getNotebook).not.toHaveBeenCalled()
  })

  it('clearUploadTasks 收起队列', async () => {
    filesApi.uploadNotebookFile.mockResolvedValue(uploaded('f-1', 'a.docx'))
    const store = useFilesStore()
    await store.uploadMany('nb-1', [new File(['a'], 'a.docx')])
    expect(store.uploadTasks).toHaveLength(1)

    store.clearUploadTasks()
    expect(store.uploadTasks).toEqual([])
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
