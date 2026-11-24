// @vitest-environment jsdom
import { beforeEach, describe, expect, it } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { mount } from '@vue/test-utils'
import type { Component } from 'vue'

import MessageList from '../components/ChatBox/MessageList.vue'
import SourceList from '../components/ChatBox/SourceList.vue'
import ChatBox from '../components/ChatBox/index.vue'
import { useNotebooksStore } from '../stores/notebooks'
import type { ChatSource, Message } from '../types'

const LONG_CONTENT =
  '矩阵的秩等于其行阶梯形中非零行的数量，也等于线性无关的列向量的最大个数。' +
  '求秩的常用做法是对矩阵做初等行变换，化到行阶梯形后数非零行；' +
  '也可以看最高阶非零子式的阶数。秩是线性代数里刻画“信息量”的核心指标，' +
  '它决定了线性方程组解的自由度。'

const SOURCES: ChatSource[] = [
  { doc_title: '线性代数.pdf', chunk_index: 2, score: 0.8231, content: LONG_CONTENT },
  { doc_title: '期末复习提纲.docx', chunk_index: 0, score: 0.71, content: '秩的几何意义' },
]

function makeMessage(patch: Partial<Message>): Message {
  return {
    id: `m-${Math.random()}`,
    role: 'assistant',
    content: '',
    timestamp: new Date().toISOString(),
    ...patch,
  }
}

function mountWithStore(
  component: Component,
  setup?: (store: ReturnType<typeof useNotebooksStore>) => void,
) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const store = useNotebooksStore()
  setup?.(store)
  return { wrapper: mount(component, { global: { plugins: [pinia] } }), store }
}

describe('检索到的相关片段渲染', () => {
  beforeEach(() => {
    localStorage.clear()
  })

  it('默认折叠，标题带条数；每项只有「序号 + 文件名 + 相似度」一行摘要', () => {
    const wrapper = mount(SourceList, { props: { sources: SOURCES } })

    const container = wrapper.get('.sources')
    expect(container.element.tagName).toBe('DETAILS')
    expect(container.attributes('open')).toBeUndefined()
    expect(wrapper.get('.sources__summary').text()).toBe('检索到的相关片段（2）')

    const items = wrapper.findAll('.source')
    expect(items).toHaveLength(2)
    expect(items[0]?.get('.source__title').text()).toBe('线性代数.pdf')
    // 序号就是第几片；「第 N 片」这种逐项重复的标签不再出现
    expect(items[0]?.get('.source__index').text()).toBe('1')
    expect(items[1]?.get('.source__index').text()).toBe('2')
    // 相似度只留数字，含义放 title / aria-label
    expect(items[0]?.get('.source__score').text()).toBe('82.3%')
    expect(items[0]?.get('.source__score').attributes('aria-label')).toContain('相似度')
  })

  it('摘要截断到 80 字左右，长内容点整行展开原文', () => {
    const wrapper = mount(SourceList, { props: { sources: SOURCES } })

    const excerpt = wrapper.findAll('.source__excerpt')[0]?.text() ?? ''
    expect(excerpt.endsWith('…')).toBe(true)
    expect(excerpt.length).toBeLessThanOrEqual(81)

    // 只有被截断的那项才可展开，且展开入口就是这一行本身
    const rows = wrapper.findAll('.source__details')
    expect(rows).toHaveLength(1)
    expect(rows[0]?.get('.source__content').text()).toBe(LONG_CONTENT)
    // 短内容不截断，也不出现可展开的行
    expect(wrapper.findAll('.source__excerpt')[1]?.text()).toBe('秩的几何意义')
    expect(wrapper.text()).not.toContain('展开原文')
  })

  it('没有来源时不渲染空区域', () => {
    const wrapper = mount(SourceList, { props: { sources: [] } })
    expect(wrapper.find('.sources').exists()).toBe(false)
  })

  it('标题诚实说明这只是检索命中的片段，不暗示回答引用过', () => {
    const wrapper = mount(SourceList, { props: { sources: SOURCES } })

    const summary = wrapper.get('.sources__summary').text()
    expect(summary).toBe('检索到的相关片段（2）')
    // 「参考来源」会让人以为答案引用了这些内容，而答案其实由模型基于工具输出生成
    expect(summary).not.toContain('参考来源')
  })

  it('assistant 消息不再展开「检索到的相关片段」面板（引用以正文编号为准）', () => {
    const { wrapper } = mountWithStore(MessageList, (store) => {
      store.messages = [
        makeMessage({ role: 'user', content: '矩阵的秩怎么求？' }),
        makeMessage({ content: '先做行变换 [1]。', sources: SOURCES }),
      ]
    })

    expect(wrapper.find('.sources').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('检索到的相关片段')
    // 正文里的编号仍在，点击可定位原文
    expect(wrapper.find('a.citation').exists()).toBe(true)
  })
})

describe('流式对话的界面状态', () => {
  beforeEach(() => {
    localStorage.clear()
  })

  it('等待区显示当前阶段，而不是固定的「正在思考」', () => {
    const { wrapper } = mountWithStore(ChatBox, (store) => {
      store.messages = [makeMessage({ role: 'user', content: '问' })]
      store.isLoading = true
      store.currentStage = { id: 'retrieve', label: '检索文档' }
      store.elapsedSeconds = 3
    })

    const waiting = wrapper.get('.chat-box__waiting')
    expect(waiting.text()).toContain('正在检索文档…')
    expect(waiting.text()).toContain('已等待 3 秒')
    expect(waiting.text()).not.toContain('正在思考')
    // 顶栏不出现 session id
    expect(wrapper.find('.chat-box__session').exists()).toBe(false)
  })

  it('还没收到首字时显示流式光标', () => {
    const { wrapper } = mountWithStore(MessageList, (store) => {
      store.messages = [
        makeMessage({ role: 'user', content: '问' }),
        makeMessage({ content: '', streaming: true }),
      ]
      store.isLoading = true
    })

    expect(wrapper.find('.msg__caret').exists()).toBe(true)
  })

  it('已经收到正文后不再显示等待光标', () => {
    const { wrapper } = mountWithStore(MessageList, (store) => {
      store.messages = [
        makeMessage({ role: 'user', content: '问' }),
        makeMessage({ content: '矩阵的秩', streaming: true }),
      ]
    })

    expect(wrapper.find('.msg__caret').exists()).toBe(false)
    expect(wrapper.text()).toContain('矩阵的秩')
  })

  it('流式中断时提示可重试，且不重复显示错误条', () => {
    const { wrapper } = mountWithStore(ChatBox, (store) => {
      store.messages = [makeMessage({ content: '已生成一半' })]
      store.interrupted = true
      store.errorMessage = 'Failed to fetch'
    })

    expect(wrapper.get('.chat-box__interrupted').text()).toContain('可重新发送重试')
    expect(wrapper.text()).toContain('已生成一半')
    expect(wrapper.find('.chat-box__error').exists()).toBe(false)
  })

  it('error 帧的错误文案走错误条展示', () => {
    const { wrapper } = mountWithStore(ChatBox, (store) => {
      store.messages = [makeMessage({ content: '部分回答' })]
      store.errorMessage = '对话失败: 模型超时'
    })

    expect(wrapper.get('.chat-box__error').text()).toBe('对话失败: 模型超时')
    expect(wrapper.find('.chat-box__interrupted').exists()).toBe(false)
  })
})
