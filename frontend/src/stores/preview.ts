import { computed, ref } from 'vue'
import { defineStore } from 'pinia'

/** 右栏正在看的原文：哪个笔记本、哪个文件、第几页 */
export interface PreviewTarget {
  notebookId: string
  fileId: string
  title: string
  page: number | null
}

/**
 * 引用预览状态。
 *
 * 单独放一个 store，是因为点角标发生在 MessageList（对话树深处），
 * 而右栏的查看器挂在 AppShell 上；用 store 比逐层传事件少绕三圈。
 */
export const usePreviewStore = defineStore('preview', () => {
  const target = ref<PreviewTarget | null>(null)

  const isOpen = computed<boolean>(() => target.value !== null)

  function open(next: PreviewTarget): void {
    target.value = next
  }

  function close(): void {
    target.value = null
  }

  return { target, isOpen, open, close }
})
