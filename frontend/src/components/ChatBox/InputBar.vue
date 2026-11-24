<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useNotebooksStore } from '../../stores/notebooks'
import ModePicker from './ModePicker.vue'

const notebooksStore = useNotebooksStore()
const draft = ref('')

const canSend = computed<boolean>(() => draft.value.trim().length > 0 && !notebooksStore.isLoading)

/**
 * 触屏设备没有 Enter / Shift+Enter 两个键，键盘文案在手机上是误导。
 * 判据用 `(hover: none)` 而不是宽度：窄窗口的桌面浏览器仍然有键盘，
 * 而触屏设备（手机、平板、部分笔记本）没有悬停能力。
 */
const isTouch = ref(false)
let hoverNoneQuery: MediaQueryList | null = null

function syncTouch(event?: MediaQueryListEvent): void {
  isTouch.value = event ? event.matches : Boolean(hoverNoneQuery?.matches)
}

onMounted(() => {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
    return
  }
  hoverNoneQuery = window.matchMedia('(hover: none)')
  syncTouch()
  hoverNoneQuery.addEventListener('change', syncTouch)
})

onUnmounted(() => {
  hoverNoneQuery?.removeEventListener('change', syncTouch)
  hoverNoneQuery = null
})

const placeholder = computed<string>(() =>
  isTouch.value
    ? '输入你的问题…'
    : '输入你的问题…（Enter 发送，Shift+Enter 换行）',
)

/** 输入框上方的提示：模式只影响后续轮，要让人看见切了什么 */
const modeHint = computed<string>(() => {
  switch (notebooksStore.learningPath) {
    case 'A':
      return '按直觉 → 原理 → 适用条件组织，事实须指回资料'
    case 'B':
      return '按要点结构组织，结论指回页码'
    default:
      return '直接回答，可用常识与网络'
  }
})

const scopeText = computed<string>(() => {
  const title = notebooksStore.currentNotebook?.title ?? '当前笔记本'
  // 与顶部统计同口径：按类别数，不把课件和试卷混成一个总数
  const materials = notebooksStore.files.filter((file) => file.category !== 'exam').length
  const exams = notebooksStore.files.filter((file) => file.category === 'exam').length
  return `范围：${title} · ${materials} 份课件 · ${exams} 份试卷`
})

async function submit(): Promise<void> {
  if (!canSend.value) {
    return
  }
  const content = draft.value
  draft.value = ''
  await notebooksStore.send(content)

  // 发送失败且用户还没继续输入时，把草稿还回去，避免内容丢失
  if (notebooksStore.errorMessage && draft.value.trim().length === 0) {
    draft.value = content
  }
}

function onKeydown(event: KeyboardEvent): void {
  // isComposing：中文输入法选词时的 Enter 不应发送
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault()
    void submit()
  }
}
</script>

<template>
  <div class="input-bar">
    <p class="input-bar__hint">下一轮：<b>{{ modeHint }}</b></p>

    <div class="input-bar__box">
      <textarea
        v-model="draft"
        class="input-bar__textarea"
        rows="1"
        :placeholder="placeholder"
        aria-label="消息输入框"
        @keydown="onKeydown"
      />

      <div class="input-bar__bar">
        <span class="input-bar__scope">
          <span class="input-bar__lock" aria-hidden="true" />
          {{ scopeText }}
        </span>

        <div class="input-bar__actions">
          <ModePicker />
          <button
            v-if="notebooksStore.isLoading"
            type="button"
            class="input-bar__send input-bar__send--cancel"
            @click="notebooksStore.cancel()"
          >
            取消
          </button>
          <button
            v-else
            type="button"
            class="input-bar__send"
            :disabled="!canSend"
            @click="submit"
          >
            发送
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.input-bar {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px 24px 14px;
  background-color: var(--color-bg);
}

.input-bar__hint {
  margin: 0;
  color: var(--color-text-muted);
  font-size: 11.5px;
}

.input-bar__hint b {
  color: var(--color-link);
  font-weight: 500;
}

.input-bar__box {
  padding: 9px 11px 7px;
  border: 1px solid var(--color-border);
  border-radius: 12px;
  background-color: var(--color-surface);
  transition:
    border-color 0.15s ease,
    box-shadow 0.15s ease;
}

.input-bar__box:focus-within {
  border-color: var(--color-accent);
  box-shadow: 0 0 0 3px var(--color-accent-soft);
}

.input-bar__textarea {
  width: 100%;
  min-height: 42px;
  padding: 0;
  border: 0;
  outline: none;
  background: transparent;
  color: var(--color-text);
  font: inherit;
  font-size: 14px;
  line-height: 1.6;
  resize: none;
}

.input-bar__textarea::placeholder {
  color: var(--color-text-muted);
}

.input-bar__bar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding-top: 3px;
}

.input-bar__scope {
  display: flex;
  align-items: center;
  gap: 6px;
  overflow: hidden;
  color: var(--color-text-muted);
  font-size: 11.5px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.input-bar__lock {
  position: relative;
  display: inline-block;
  width: 12px;
  height: 12px;
  border: 1px solid var(--color-text-muted);
  border-radius: 2px;
}

.input-bar__lock::after {
  position: absolute;
  top: 4px;
  right: 2px;
  left: 2px;
  height: 1px;
  background-color: var(--color-text-muted);
  content: '';
}

.input-bar__actions {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-left: auto;
}

.input-bar__send {
  padding: 5px 13px;
  border: 0;
  border-radius: 8px;
  background-color: var(--color-accent);
  color: var(--color-on-accent);
  font-size: 13px;
  font-weight: 600;
}

.input-bar__send:hover:not(:disabled) {
  background-color: var(--color-accent-hover);
}

.input-bar__send:disabled {
  cursor: not-allowed;
  opacity: 0.45;
}

.input-bar__send--cancel {
  background-color: var(--color-surface-2);
  color: var(--color-text);
}
</style>
