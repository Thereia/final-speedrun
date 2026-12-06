// @vitest-environment jsdom
import { beforeEach, describe, expect, it } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { mount } from '@vue/test-utils'
import type { Component } from 'vue'

import MessageList from '../components/ChatBox/MessageList.vue'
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

describe('来源片段不再以面板形式渲染', () => {
  beforeEach(() => {
    localStorage.clear()
  })

  // 片段面板（原 SourceList 组件）已从对话页移除：引用改成正文里的 [n] 编号链接，
  // 点击后按编号定位原文。这里钉住「面板不会被重新加回来」——它曾经显示一个
  // 相似度百分比，而混合检索的排序由融合决定，那个数字与顺序不再等价。
  it('assistant 消息不展开「检索到的相关片段」面板（引用以正文编号为准）', () => {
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
