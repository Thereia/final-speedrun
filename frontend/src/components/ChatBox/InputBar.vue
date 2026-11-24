<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useChatStore } from '../../stores/chat'

const chatStore = useChatStore()
const draft = ref('')

const canSend = computed<boolean>(() => draft.value.trim().length > 0 && !chatStore.isLoading)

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
  // jsdom / 老浏览器可能没有 matchMedia：保持桌面文案，不要抛错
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

async function submit(): Promise<void> {
  if (!canSend.value) {
    return
  }
  const content = draft.value
  draft.value = ''
  await chatStore.send(content)

  // 发送失败且用户还没继续输入时，把草稿还回去，避免内容丢失
  if (chatStore.errorMessage && draft.value.trim().length === 0) {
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

function resetConversation(): void {
  chatStore.startNewConversation()
  draft.value = ''
}
</script>

<template>
  <div class="input-bar">
    <div class="input-bar__box">
      <textarea
        v-model="draft"
        class="input-bar__textarea"
        rows="2"
        :placeholder="placeholder"
        aria-label="消息输入框"
        @keydown="onKeydown"
      />
      <button
        v-if="chatStore.isLoading"
        type="button"
        class="input-bar__send input-bar__send--cancel"
        @click="chatStore.cancel()"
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

    <div class="input-bar__footer">
      <span v-if="!isTouch" class="input-bar__hint">Enter 发送 · Shift+Enter 换行</span>
      <button
        type="button"
        class="input-bar__new"
        :disabled="chatStore.isLoading"
        @click="resetConversation"
      >
        新对话
      </button>
    </div>
  </div>
</template>

<style scoped>
.input-bar {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px 16px 12px;
  border-top: 1px solid var(--color-border);
  background-color: var(--color-surface);
}

.input-bar__box {
  display: flex;
  align-items: flex-end;
  gap: 8px;
}

.input-bar__textarea {
  flex: 1;
  min-height: 46px;
  max-height: 160px;
  padding: 9px 12px;
  resize: vertical;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background-color: var(--color-bg);
  color: var(--color-text);
  font-size: var(--font-size-body);
  line-height: 1.5;
}

.input-bar__textarea::placeholder {
  color: var(--color-text-muted);
}

.input-bar__textarea:focus {
  border-color: var(--color-accent);
  outline: none;
}

.input-bar__send {
  flex: none;
  padding: 9px 16px;
  border: 1px solid transparent;
  border-radius: var(--radius-md);
  background-color: var(--color-accent);
  color: var(--color-on-accent);
  font-size: var(--font-size-ui);
  font-weight: 600;
  transition:
    background-color 0.15s ease,
    opacity 0.15s ease;
}

.input-bar__send:hover:not(:disabled) {
  background-color: var(--color-accent-hover);
}

.input-bar__send:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.input-bar__footer {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
}

/* 触屏上不渲染键盘提示，靠 margin-right: auto 让「新对话」仍然靠右 */
.input-bar__hint {
  margin-right: auto;
  font-size: var(--font-size-aux);
  color: var(--color-text-muted);
}

.input-bar__new {
  padding: 3px 10px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: transparent;
  color: var(--color-text-muted);
  font-size: var(--font-size-ui);
}

.input-bar__new:hover:not(:disabled) {
  border-color: var(--color-accent);
  color: var(--color-accent);
}

.input-bar__new:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

/*
 * 触屏才放大命中区域：桌面保持现在的视觉尺寸。
 * 44×44 是 WCAG 2.5.5 / Apple HIG 的最小触控建议值。
 */
@media (pointer: coarse) {
  .input-bar__send {
    min-width: 44px;
    min-height: 44px;
    padding: 0 18px;
  }

  .input-bar__new {
    min-width: 44px;
    min-height: 44px;
    padding: 0 14px;
  }
}
</style>
