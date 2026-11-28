// @vitest-environment jsdom
import { afterEach, describe, expect, it } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import QuizGenerateDialog from '../components/ArtifactRail/QuizGenerateDialog.vue'
import type { NotebookFile } from '../api/notebooks'
import type { CreateQuizSetOptions } from '../api/quiz-sets'

/**
 * 生成表单的「资料多选」与「方向」。
 *
 * 断言只走组件对外的那两面：传入的 files 渲染成什么、确认时 emit 出什么。
 * 请求体最终长什么样归 api 层（quiz-sets-api.test.ts 钉着），这里管的是
 * 「用户勾了哪几份 → 交给谁」这一步的语义：全选与全不选都不传 fileIds。
 */

function file(
  patch: Partial<NotebookFile> & { file_id: string; title: string },
): NotebookFile {
  return {
    doc_type: 'pdf',
    category: 'material',
    chunk_count: 8,
    added_at: '2026-11-25T10:00:00Z',
    is_enabled: true,
    ...patch,
  }
}

const MATERIALS: NotebookFile[] = [
  file({ file_id: 'f-lex', title: 'Chapter 02--词法分析.pdf' }),
  file({ file_id: 'f-parse', title: 'Chapter 03--语法分析.pdf' }),
  // 刚传上来还没切片：能列出来但不能选
  file({ file_id: 'f-raw', title: '第 5 章 语法制导翻译.pdf', chunk_count: 0 }),
]
const EXAM: NotebookFile[] = [
  // 试卷不能作为出题来源（S5）：它切成题之后只当知识点的参考题
  file({ file_id: 'f-exam', title: '2025 期末真题.pdf', category: 'exam', chunk_count: 0 }),
]

function mountDialog(files: NotebookFile[]) {
  return mount(QuizGenerateDialog, {
    props: { open: true, submitting: false, files },
  })
}

/** 弹层 Teleport 到 body：v-model / 勾选都走真实 DOM */
function el<T extends Element>(selector: string): T {
  const node = document.querySelector<T>(selector)
  if (!node) {
    throw new Error(`找不到 ${selector}`)
  }
  return node
}

function checkboxOf(fileId: string): HTMLInputElement {
  return el<HTMLInputElement>(`.quiz-generate__file-input[data-file-id="${fileId}"]`)
}

/** 勾 / 取消勾一份资料（click 会同时翻 checked 并派发 change） */
async function toggleFile(fileId: string): Promise<void> {
  checkboxOf(fileId).click()
  await flushPromises()
}

async function confirm(wrapper: ReturnType<typeof mountDialog>): Promise<CreateQuizSetOptions> {
  el<HTMLButtonElement>('.quiz-generate__confirm').click()
  await flushPromises()
  const events = wrapper.emitted('confirm')
  expect(events).toBeTruthy()
  const last = events?.[(events?.length ?? 0) - 1]?.[0]
  return (last ?? {}) as CreateQuizSetOptions
}

afterEach(() => {
  document.body.innerHTML = ''
})

describe('生成表单：资料多选', () => {
  it('列出本来源下的文件，默认全选，没有切片的禁用并给原因', async () => {
    mountDialog(MATERIALS)
    await flushPromises()

    expect(document.querySelectorAll('.quiz-generate__file')).toHaveLength(3)
    expect(checkboxOf('f-lex').checked).toBe(true)
    expect(checkboxOf('f-parse').checked).toBe(true)

    // 没有切片的那份：勾不动，并且说明为什么
    const raw = checkboxOf('f-raw')
    expect(raw.checked).toBe(false)
    expect(raw.disabled).toBe(true)
    const reason = document.querySelectorAll('.quiz-generate__file-reason')
    expect(reason).toHaveLength(1)
    expect(reason[0]?.textContent).toContain('该文件没有切片，无法出题')
  })

  it('全选时确认不带 fileIds（契约：省略 = 全部可用资料）', async () => {
    const wrapper = mountDialog(MATERIALS)
    await flushPromises()

    const options = await confirm(wrapper)

    // 难度整条删掉（§5），题型是「允许哪些」（§6）：默认两种都允许
    // 「来源」也删掉了（S5）：出题只有课件一条路，请求体里不该再出现 source
    expect(options).toEqual({
      count: 5,
      quizTypes: ['single_choice', 'fill_blank'],
    })
    expect('source' in options).toBe(false)
    expect('fileIds' in options).toBe(false)
    expect('difficulty' in options).toBe(false)
  })

  it('取消一份资料后只提交剩下的那几份', async () => {
    const wrapper = mountDialog(MATERIALS)
    await flushPromises()

    await toggleFile('f-parse')
    const options = await confirm(wrapper)

    // 禁用项（f-raw）从来不算“已选”，所以剩下的只有 f-lex 一份
    expect(options.fileIds).toEqual(['f-lex'])
  })

  it('一份都不勾等于「全部可用资料」，也不带 fileIds', async () => {
    const wrapper = mountDialog(MATERIALS)
    await flushPromises()

    await toggleFile('f-lex')
    await toggleFile('f-parse')
    expect(checkboxOf('f-lex').checked).toBe(false)
    const options = await confirm(wrapper)

    // 契约 §2.1：空数组与省略同义，所以这里绝不发一个空数组
    expect('fileIds' in options).toBe(false)
  })

  it('试卷根本不出现在「资料」里（S5：试卷不能作为出题来源）', async () => {
    const wrapper = mountDialog([...MATERIALS, ...EXAM])
    await flushPromises()

    const rows = document.querySelectorAll('.quiz-generate__file')
    expect(rows).toHaveLength(3)
    expect(document.querySelector('.quiz-generate__file-input[data-file-id="f-exam"]')).toBeNull()
    // 也没有「来源」这一行：留一个切不过去的开关比没有更糟
    expect(document.querySelector('.quiz-generate__source')).toBeNull()

    const options = await confirm(wrapper)
    expect('source' in options).toBe(false)
    expect('fileIds' in options).toBe(false)
  })

  it('一份课件都没有时给一句话，不是空白一片', async () => {
    mountDialog(EXAM)
    await flushPromises()

    expect(document.querySelectorAll('.quiz-generate__file')).toHaveLength(0)
    expect(document.querySelector('.quiz-generate__note')?.textContent).toContain(
      '还没有课件资料',
    )
  })
})

describe('生成表单：题型', () => {
  it('简答题已放开：勾得上，勾了就会发给后端', async () => {
    const wrapper = mountDialog(MATERIALS)
    await flushPromises()

    const shortAnswer = el<HTMLInputElement>('.quiz-generate__type-input[data-type="short_answer"]')
    // Q4 之前这一项是置灰的（判卷链路还没模型判卷）
    expect(shortAnswer.disabled).toBe(false)
    expect(shortAnswer.checked).toBe(false)
    expect(shortAnswer.closest('label')?.getAttribute('title')).toBeNull()

    shortAnswer.click()
    await flushPromises()

    // 提交时按后端固定顺序归一：选择 / 填空 / 简答
    expect((await confirm(wrapper)).quizTypes).toEqual([
      'single_choice',
      'fill_blank',
      'short_answer',
    ])
  })

  it('三种题型都能单独勾：只勾简答时只发简答', async () => {
    const wrapper = mountDialog(MATERIALS)
    await flushPromises()

    el<HTMLInputElement>('.quiz-generate__type-input[data-type="single_choice"]').click()
    el<HTMLInputElement>('.quiz-generate__type-input[data-type="fill_blank"]').click()
    el<HTMLInputElement>('.quiz-generate__type-input[data-type="short_answer"]').click()
    await flushPromises()

    expect((await confirm(wrapper)).quizTypes).toEqual(['short_answer'])
  })
})

describe('生成表单：方向', () => {
  it('填了就进 topic（去首尾空格）', async () => {
    const wrapper = mountDialog(MATERIALS)
    await flushPromises()

    const input = el<HTMLInputElement>('.quiz-generate__topic')
    input.value = '  第 3 章 LR 分析 '
    input.dispatchEvent(new Event('input'))
    await flushPromises()

    const options = await confirm(wrapper)
    expect(options.topic).toBe('第 3 章 LR 分析')
  })

  it('留空/只填空格时不带 topic（留空 = 按整份资料覆盖）', async () => {
    const wrapper = mountDialog(MATERIALS)
    await flushPromises()

    const input = el<HTMLInputElement>('.quiz-generate__topic')
    input.value = '   '
    input.dispatchEvent(new Event('input'))
    await flushPromises()

    const options = await confirm(wrapper)
    expect('topic' in options).toBe(false)
  })

  it('文案写明只影响倾向、不限制考点范围（Q3 起它是选点的软因子）', async () => {
    mountDialog(MATERIALS)
    await flushPromises()

    const label = document.querySelector('label[for$="-topic"]')?.textContent ?? ''
    expect(label).toContain('只影响题目倾向')
    expect(label).toContain('不限制考点范围')
  })
})
