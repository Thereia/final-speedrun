// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'

import InputBar from '../components/ChatBox/InputBar.vue'

type Listener = (event: MediaQueryListEvent) => void

/** jsdom 没有 matchMedia，测试里按需替身：只关心 (hover: none) 这一条 */
function stubHoverNone(matches: boolean) {
  const listeners = new Set<Listener>()
  const query = {
    matches,
    media: '(hover: none)',
    onchange: null,
    addEventListener: (_type: string, listener: Listener) => listeners.add(listener),
    removeEventListener: (_type: string, listener: Listener) => listeners.delete(listener),
    addListener: () => undefined,
    removeListener: () => undefined,
    dispatchEvent: () => false,
  }
  window.matchMedia = vi.fn().mockReturnValue(query) as unknown as typeof window.matchMedia
  return { query, listeners }
}

describe('输入框提示要区分触屏与桌面', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    localStorage.clear()
  })

  afterEach(() => {
    // @ts-expect-error jsdom 原本没有 matchMedia，测完还原成 undefined
    delete window.matchMedia
    vi.restoreAllMocks()
  })

  it('桌面保留 Enter / Shift+Enter 说明', () => {
    stubHoverNone(false)
    const wrapper = mount(InputBar)

    expect(wrapper.get('textarea').attributes('placeholder')).toContain('Enter 发送')
    expect(wrapper.get('textarea').attributes('placeholder')).toContain('Shift+Enter 换行')
    expect(wrapper.get('.input-bar__hint').text()).toContain('Shift+Enter')
  })

  it('触屏不出现键盘文案（触屏没有这两个键）', async () => {
    stubHoverNone(true)
    const wrapper = mount(InputBar)
    // 触屏判定在 onMounted 里读，读到之后要等一次渲染刷新
    await nextTick()

    const placeholder = wrapper.get('textarea').attributes('placeholder') ?? ''
    expect(placeholder).toBe('输入你的问题…')
    expect(placeholder).not.toContain('Enter')
    // 输入框下方那条提示同理
    expect(wrapper.find('.input-bar__hint').exists()).toBe(false)
  })

  it('触屏判定变化时文案跟着变（旋屏 / 外接键盘）', async () => {
    const { listeners } = stubHoverNone(true)
    const wrapper = mount(InputBar)
    await nextTick()

    expect(wrapper.get('textarea').attributes('placeholder')).toBe('输入你的问题…')

    // 模拟从触屏切到有悬停能力的指针
    listeners.forEach((listener) => listener({ matches: false } as MediaQueryListEvent))
    await nextTick()

    expect(wrapper.get('textarea').attributes('placeholder')).toContain('Shift+Enter')
    expect(wrapper.find('.input-bar__hint').exists()).toBe(true)
  })
})
