// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import { nextTick } from 'vue'

/**
 * 账号弹层只依赖 auth store，而 store 只依赖 apiClient.post / delete。
 * 整模块替换掉，避免真的发请求，也避免 axios 适配器依赖浏览器网络。
 */
const api = vi.hoisted(() => ({
  post: vi.fn(),
  delete: vi.fn(),
}))

vi.mock('../api/index', () => ({
  default: api,
  // store 监听的两个事件名来自 api 模块，mock 里要一并给出
  AUTH_LOGOUT_EVENT: 'auth:logout',
  AUTH_TOKEN_REFRESHED_EVENT: 'auth:tokens-refreshed',
}))

import AccountDialog from '../components/ui/AccountDialog.vue'
import { useAuthStore } from '../stores/auth'

type DialogProps = { open: boolean }

function mountDialog(overrides: Partial<DialogProps> = {}) {
  const pinia = createPinia()
  setActivePinia(pinia)
  return mount(AccountDialog, {
    props: { open: true, ...overrides },
    global: { plugins: [pinia] },
  })
}

/** 弹层 Teleport 到 body，wrapper 里查不到，只能从 document 取 */
function bySelector<T extends Element>(selector: string): T {
  const element = document.body.querySelector<T>(selector)
  if (!element) {
    throw new Error(`找不到元素：${selector}`)
  }
  return element
}

function field(name: string): HTMLInputElement {
  return bySelector<HTMLInputElement>(`input[name="${name}"]`)
}

function passwordButton(): HTMLButtonElement {
  return bySelector<HTMLButtonElement>('.account-dialog__button--primary')
}

function deleteButton(): HTMLButtonElement {
  return bySelector<HTMLButtonElement>('.account-dialog__button--danger')
}

async function type(name: string, value: string): Promise<void> {
  const input = field(name)
  input.value = value
  input.dispatchEvent(new Event('input', { bubbles: true }))
  await nextTick()
}

async function settle(): Promise<void> {
  await nextTick()
  await nextTick()
}

async function fillValidPasswordForm(): Promise<void> {
  await type('old_password', 'old-password-1')
  await type('new_password', 'new-password-1')
  await type('confirm_password', 'new-password-1')
}

function seedLogin(): void {
  localStorage.setItem('access_token', 'access-token-1')
  localStorage.setItem('refresh_token', 'refresh-token-1')
  localStorage.setItem('username', 'alice')
}

beforeEach(() => {
  localStorage.clear()
  api.post.mockReset()
  api.delete.mockReset()
})

afterEach(() => {
  document.body.innerHTML = ''
})

describe('账号弹层', () => {
  it('新密码为空、过短、两次不一致或与旧密码相同时禁用确认', async () => {
    mountDialog()
    await settle()

    expect(passwordButton().disabled).toBe(true)

    await type('old_password', 'old-password-1')
    await type('new_password', 'short')
    expect(passwordButton().disabled).toBe(true)
    expect(document.body.textContent).toContain('新密码至少 8 位')

    await type('new_password', 'new-password-1')
    await type('confirm_password', 'new-password-2')
    expect(passwordButton().disabled).toBe(true)
    expect(document.body.textContent).toContain('两次输入的新密码不一致')

    await type('confirm_password', 'new-password-1')
    expect(passwordButton().disabled).toBe(false)

    await type('new_password', 'old-password-1')
    await type('confirm_password', 'old-password-1')
    expect(passwordButton().disabled).toBe(true)
    expect(document.body.textContent).toContain('新密码不能与当前密码相同')
  })

  it('改密码调用 /auth/password，成功后展示提示并清掉本地登录态', async () => {
    seedLogin()
    api.post.mockResolvedValue({ data: null, status: 204 })

    mountDialog()
    await settle()
    await fillValidPasswordForm()

    passwordButton().click()
    await flushPromises()

    expect(api.post).toHaveBeenCalledWith('/auth/password', {
      old_password: 'old-password-1',
      new_password: 'new-password-1',
    })
    // 改密成功后服务端已吊销 token，本地也必须马上退出登录
    expect(localStorage.getItem('access_token')).toBeNull()
    expect(localStorage.getItem('refresh_token')).toBeNull()
    expect(localStorage.getItem('username')).toBeNull()
    expect(bySelector<HTMLElement>('.account-dialog__status').textContent).toContain(
      '密码已修改，请重新登录',
    )
    // 提示必须活到登录页：logout 会卸载弹层，只写在弹层里等于没提示
    expect(useAuthStore().notice).toBe('密码已修改，请重新登录')
  })

  it('删账号要先输当前密码，二次确认后才调用接口，成功后清 token', async () => {
    seedLogin()
    api.delete.mockResolvedValue({ data: null, status: 204 })

    mountDialog()
    await settle()

    // 密码为空：按钮禁用，点了也不会弹确认框
    expect(deleteButton().disabled).toBe(true)
    deleteButton().click()
    await settle()
    expect(document.body.querySelector('.confirm-dialog')).toBeNull()
    expect(api.delete).not.toHaveBeenCalled()

    await type('delete_password', 'old-password-1')
    expect(deleteButton().disabled).toBe(false)

    deleteButton().click()
    await settle()

    expect(bySelector<HTMLElement>('.confirm-dialog__message').textContent).toContain(
      '确定删除账号吗',
    )
    // 只是弹了二次确认，还没发请求
    expect(api.delete).not.toHaveBeenCalled()

    bySelector<HTMLButtonElement>('.confirm-dialog__button--confirm').click()
    await flushPromises()

    expect(api.delete).toHaveBeenCalledWith('/auth/account', {
      data: { password: 'old-password-1' },
    })
    expect(localStorage.getItem('access_token')).toBeNull()
    expect(localStorage.getItem('refresh_token')).toBeNull()
    expect(localStorage.getItem('username')).toBeNull()
    expect(useAuthStore().notice).toBe('账号已删除')
  })

  it('后端 400 的 message 展示在弹层里，且不清登录态', async () => {
    seedLogin()
    api.post.mockRejectedValue(new Error('当前密码不正确'))

    mountDialog()
    await settle()
    await fillValidPasswordForm()

    passwordButton().click()
    await flushPromises()

    expect(bySelector<HTMLElement>('.account-dialog__error').textContent).toContain(
      '当前密码不正确',
    )
    expect(passwordButton().disabled).toBe(false)
    // 密码错不是登录态失效：token 不动
    expect(localStorage.getItem('access_token')).toBe('access-token-1')
  })

  it('按 Esc 关闭，并把焦点还给打开前的元素', async () => {
    const opener = document.createElement('button')
    opener.textContent = '账号'
    document.body.append(opener)
    opener.focus()

    const wrapper = mountDialog({ open: false })
    await settle()

    await wrapper.setProps({ open: true })
    await settle()
    expect(document.activeElement).toBe(field('old_password'))

    field('old_password').dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }),
    )
    await nextTick()
    expect(wrapper.emitted('close')).toHaveLength(1)

    await wrapper.setProps({ open: false })
    await settle()
    expect(document.activeElement).toBe(opener)
  })
})
