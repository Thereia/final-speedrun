// @vitest-environment jsdom
import { afterEach, describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import ConfirmDialog from '../components/ui/ConfirmDialog.vue'

type DialogProps = {
  open: boolean
  title: string
  message: string
  confirmText: string
  danger: boolean
}

function mountDialog(overrides: Partial<DialogProps> = {}) {
  return mount(ConfirmDialog, {
    props: {
      open: true,
      title: '删除笔记本',
      message: '确定删除笔记本「操作系统复习」吗？笔记本内的文件会一并移除。',
      ...overrides,
    },
  })
}

function bySelector<T extends Element>(selector: string): T {
  const element = document.body.querySelector<T>(selector)
  if (!element) {
    throw new Error(`找不到元素：${selector}`)
  }
  return element
}

function button(kind: 'confirm' | 'cancel'): HTMLButtonElement {
  return bySelector<HTMLButtonElement>(`.confirm-dialog__button--${kind}`)
}

async function click(target: HTMLElement): Promise<void> {
  target.click()
  await nextTick()
}

async function settle(): Promise<void> {
  await nextTick()
  await nextTick()
}

afterEach(() => {
  document.body.innerHTML = ''
})

describe('确认弹层', () => {
  it('打开后焦点落在「取消」上，并带完整的对话框语义', async () => {
    mountDialog()
    await settle()

    const panel = bySelector<HTMLElement>('[role="dialog"]')
    expect(panel.getAttribute('aria-modal')).toBe('true')

    const titleId = panel.getAttribute('aria-labelledby') ?? ''
    const messageId = panel.getAttribute('aria-describedby') ?? ''
    expect(document.getElementById(titleId)?.textContent).toBe('删除笔记本')
    expect(document.getElementById(messageId)?.textContent).toContain('笔记本内的文件会一并移除')

    // 破坏性操作默认焦点在取消，误按回车不会直接删掉东西
    expect(document.activeElement).toBe(button('cancel'))
    expect(button('confirm').textContent).toBe('删除')
  })

  it('点确认只发 confirm，点取消只发 cancel', async () => {
    const wrapper = mountDialog()
    await settle()

    await click(button('confirm'))
    expect(wrapper.emitted('confirm')).toHaveLength(1)
    expect(wrapper.emitted('cancel')).toBeUndefined()

    await click(button('cancel'))
    expect(wrapper.emitted('cancel')).toHaveLength(1)
  })

  it('按 Esc 取消', async () => {
    const wrapper = mountDialog()
    await settle()

    button('cancel').dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    await nextTick()

    expect(wrapper.emitted('cancel')).toHaveLength(1)
    expect(wrapper.emitted('confirm')).toBeUndefined()
  })

  it('点背板取消，点面板本身不取消', async () => {
    const wrapper = mountDialog()
    await settle()

    await click(bySelector<HTMLElement>('.confirm-dialog__panel'))
    expect(wrapper.emitted('cancel')).toBeUndefined()

    await click(bySelector<HTMLElement>('.confirm-dialog'))
    expect(wrapper.emitted('cancel')).toHaveLength(1)
  })

  it('关闭后把焦点还给打开前的元素', async () => {
    const opener = document.createElement('button')
    opener.textContent = '打开弹层'
    document.body.append(opener)
    opener.focus()

    const wrapper = mountDialog({ open: false })
    await settle()

    await wrapper.setProps({ open: true })
    await settle()
    expect(document.activeElement).toBe(button('cancel'))

    await wrapper.setProps({ open: false })
    await settle()
    expect(document.activeElement).toBe(opener)
  })

  it('confirmText 与 danger=false 可覆盖默认危险样式', async () => {
    mountDialog({ confirmText: '移除', danger: false })
    await settle()

    const confirmButton = button('confirm')
    expect(confirmButton.textContent).toBe('移除')
    expect(confirmButton.classList.contains('confirm-dialog__button--primary')).toBe(true)
    expect(confirmButton.classList.contains('confirm-dialog__button--danger')).toBe(false)
  })
})
