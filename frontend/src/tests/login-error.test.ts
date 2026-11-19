// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'

/**
 * 只替换 apiClient 的 post，保留真实的 auth store：
 * 这样错误会沿「拦截器 → store → 页面 catch」的真实路径走到界面。
 * 其他命名导出（事件名常量等）沿用真实值，避免 auth store 的事件监听被 mock 成 undefined。
 */
const postMock = vi.hoisted(() => vi.fn())
vi.mock('../api/index', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/index')>()
  return { ...actual, default: { post: postMock } }
})

import LoginPage from '../views/LoginPage.vue'
import { useAuthStore } from '../stores/auth'

async function mountAndSubmit(rawMessage: string) {
  postMock.mockRejectedValue(new Error(rawMessage))
  const pinia = createPinia()
  setActivePinia(pinia)
  const wrapper = mount(LoginPage, { global: { plugins: [pinia] } })

  // 切到注册：password 长度校验只在注册接口上触发
  await wrapper.findAll('[role="tab"]')[1]?.trigger('click')
  await wrapper.findAll('input')[0]?.setValue('alice')
  await wrapper.findAll('input')[1]?.setValue('short')
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  return wrapper
}

describe('登录/注册的错误文案', () => {
  beforeEach(() => {
    localStorage.clear()
    postMock.mockReset()
  })

  it.each([
    ['Value error, password 至少 8 位', 'password 至少 8 位'],
    ['Assertion failed, 用户名不能包含空格', '用户名不能包含空格'],
  ])('剥掉框架前缀后只显示校验器文案：%s', async (raw, expected) => {
    const wrapper = await mountAndSubmit(raw)

    expect(wrapper.get('.login__error').text()).toBe(expected)
    expect(wrapper.get('.login__error').text()).not.toContain('Value error')
    expect(wrapper.get('.login__error').text()).not.toContain('Assertion failed')
  })

  it('改密 / 删号后回到登录页能看到提示', () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    const auth = useAuthStore()
    auth.logout('密码已修改，请重新登录')

    const wrapper = mount(LoginPage, { global: { plugins: [pinia] } })

    expect(wrapper.get('.login__notice').text()).toBe('密码已修改，请重新登录')
    // 提示由 store 跨页携带：弹层在 logout 那一刻就被卸载了，写在本页只会丢
    expect(auth.notice).toBe('密码已修改，请重新登录')
  })
})
