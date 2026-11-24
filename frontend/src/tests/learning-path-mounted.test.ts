// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { mount, flushPromises } from '@vue/test-utils'

vi.mock('../api/chat', () => ({
  streamNotebookChat: vi.fn(),
  listConversations: vi.fn().mockResolvedValue([]),
  loadConversationMessages: vi.fn().mockResolvedValue([]),
}))
vi.mock('../api/notebooks', () => ({
  listNotebooks: vi.fn().mockResolvedValue([]),
  getNotebook: vi.fn(),
  createNotebook: vi.fn(),
  renameNotebook: vi.fn(),
  deleteNotebook: vi.fn(),
}))
vi.mock('../api/files', () => ({
  uploadNotebookFile: vi.fn(),
  deleteNotebookFile: vi.fn(),
  setNotebookFileEnabled: vi.fn(),
}))

import ChatBox from '../components/ChatBox/index.vue'
import { useChatStore } from '../stores/chat'

describe('三条学习路径必须在界面上可达', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    localStorage.clear()
  })

  it('对话区渲染出路径切换器，三个选项都在', async () => {
    const wrapper = mount(ChatBox)
    await flushPromises()

    // 模式收进输入框右侧的胶囊里，点开才列出三项
    await wrapper.get('.mode-picker__trigger').trigger('click')
    const labels = wrapper.findAll('.mode-picker__item-label').map((n) => n.text())
    expect(labels).toEqual(['日常解释', '深度理解', '考试专注'])
  })

  it('点「考试专注」会真的改掉 store 里的 learningPath（而不是永远 C）', async () => {
    const store = useChatStore()
    const wrapper = mount(ChatBox)
    await flushPromises()
    expect(store.learningPath).toBe('C')

    await wrapper.get('.mode-picker__trigger').trigger('click')
    const items = wrapper.findAll('.mode-picker__item')
    await items[2].trigger('click')

    expect(store.learningPath).toBe('B')
    expect(wrapper.get('.mode-picker__trigger').text()).toContain('考试专注')
  })
})
