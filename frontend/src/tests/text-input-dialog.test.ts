// @vitest-environment jsdom
import { afterEach, describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import TextInputDialog from '../components/ui/TextInputDialog.vue'

type DialogProps = {
  open: boolean
  title: string
  initial: string
  label: string
  maxlength: number
}

function mountDialog(overrides: Partial<DialogProps> = {}) {
  return mount(TextInputDialog, {
    props: {
      open: true,
      title: '重命名笔记本',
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

function input(): HTMLInputElement {
  return bySelector<HTMLInputElement>('.text-input-dialog__input')
}

function button(kind: 'confirm' | 'cancel'): HTMLButtonElement {
  return bySelector<HTMLButtonElement>(`.text-input-dialog__button--${kind}`)
}

async function settle(): Promise<void> {
  await nextTick()
  await nextTick()
}

async function type(value: string): Promise<void> {
  const field = input()
  field.value = value
  field.dispatchEvent(new Event('input', { bubbles: true }))
  await nextTick()
}

afterEach(() => {
  document.body.innerHTML = ''
})

describe('文本输入弹层', () => {
  it('打开时聚焦输入框并全选初始值', async () => {
    mountDialog({ initial: '操作系统复习' })
    await settle()

    const panel = bySelector<HTMLElement>('[role="dialog"]')
    expect(panel.getAttribute('aria-modal')).toBe('true')
    expect(document.getElementById(panel.getAttribute('aria-labelledby') ?? '')?.textContent).toBe(
      '重命名笔记本',
    )

    const field = input()
    expect(document.activeElement).toBe(field)
    expect(field.value).toBe('操作系统复习')
    expect(field.selectionStart).toBe(0)
    expect(field.selectionEnd).toBe('操作系统复习'.length)
  })

  it('空值或全空白时确认按钮禁用，输入有效值后可用', async () => {
    const wrapper = mountDialog({ initial: '' })
    await settle()

    expect(button('confirm').disabled).toBe(true)

    await type('   ')
    expect(button('confirm').disabled).toBe(true)
    button('confirm').click()
    await nextTick()
    expect(wrapper.emitted('confirm')).toBeUndefined()

    await type('操作系统（新）')
    expect(button('confirm').disabled).toBe(false)
  })

  it('点确认发出去除首尾空白后的值', async () => {
    const wrapper = mountDialog({ initial: '旧标题' })
    await settle()

    await type('  操作系统（新）  ')
    button('confirm').click()
    await nextTick()

    expect(wrapper.emitted('confirm')).toEqual([['操作系统（新）']])
  })

  it('按 Enter 提交，按 Esc 取消', async () => {
    const wrapper = mountDialog({ initial: '旧标题' })
    await settle()

    await type('新标题')
    input().dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }),
    )
    await nextTick()
    expect(wrapper.emitted('confirm')).toEqual([['新标题']])

    input().dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }),
    )
    await nextTick()
    expect(wrapper.emitted('cancel')).toHaveLength(1)
  })

  it('空白值按 Enter 不提交', async () => {
    const wrapper = mountDialog({ initial: '' })
    await settle()

    input().dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }),
    )
    await nextTick()

    expect(wrapper.emitted('confirm')).toBeUndefined()
  })

  it('点背板不关闭，只有取消与 Esc 能退出', async () => {
    const wrapper = mountDialog({ initial: '旧标题' })
    await settle()

    bySelector<HTMLElement>('.text-input-dialog').click()
    await nextTick()

    expect(wrapper.emitted('cancel')).toBeUndefined()
    expect(document.body.querySelector('.text-input-dialog')).not.toBeNull()

    button('cancel').click()
    await nextTick()
    expect(wrapper.emitted('cancel')).toHaveLength(1)
  })

  it('maxlength 与 label 透传到输入框', async () => {
    mountDialog({ label: '笔记本名称', maxlength: 50 })
    await settle()

    const field = input()
    expect(field.maxLength).toBe(50)
    const label = bySelector<HTMLLabelElement>('.text-input-dialog__label')
    expect(label.textContent?.trim()).toBe('笔记本名称')
    expect(label.htmlFor).toBe(field.id)
  })

  it('关闭后把焦点还给打开前的元素', async () => {
    const opener = document.createElement('button')
    opener.textContent = '打开弹层'
    document.body.append(opener)
    opener.focus()

    const wrapper = mountDialog({ open: false, initial: '' })
    await settle()

    await wrapper.setProps({ open: true })
    await settle()
    expect(document.activeElement).toBe(input())

    await wrapper.setProps({ open: false })
    await settle()
    expect(document.activeElement).toBe(opener)
  })
})
