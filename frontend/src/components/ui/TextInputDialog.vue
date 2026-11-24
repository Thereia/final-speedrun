<script lang="ts">
/** 同一页面可能同时存在多个弹层，用模块级递增 id 保证 aria 关联不串 */
let dialogIdSeed = 0
</script>

<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'

const props = withDefaults(
  defineProps<{
    open: boolean
    title: string
    initial?: string
    label?: string
    maxlength?: number
  }>(),
  {
    initial: '',
    label: '',
    maxlength: 200,
  },
)

const emit = defineEmits<{ confirm: [value: string]; cancel: [] }>()

const uid = `text-input-dialog-${++dialogIdSeed}`
const titleId = `${uid}-title`
const inputId = `${uid}-input`

const value = ref(props.initial)
const inputRef = ref<HTMLInputElement | null>(null)
/** 弹层打开前的焦点位置，关闭后还回去 */
let lastFocused: HTMLElement | null = null

/** 全空白等于没填：在弹层里就拦住，别让后端白跑一次请求 */
const canConfirm = computed(() => value.value.trim().length > 0)

function rememberFocus(): void {
  lastFocused = document.activeElement instanceof HTMLElement ? document.activeElement : null
}

function restoreFocus(): void {
  if (lastFocused?.isConnected) {
    lastFocused.focus()
  }
  lastFocused = null
}

function focusInput(): void {
  inputRef.value?.focus()
  // 打开就全选：改名场景下大多数人是整体替换，不是接着往后输
  inputRef.value?.select()
}

function onCancel(): void {
  emit('cancel')
}

function onConfirm(): void {
  if (!canConfirm.value) {
    return
  }
  emit('confirm', value.value.trim())
}

watch(
  () => props.open,
  (open) => {
    if (!open) {
      restoreFocus()
      return
    }
    value.value = props.initial
    rememberFocus()
    // v-if 要等下一次渲染才产出输入框，此时 inputRef 还是 null
    void nextTick(focusInput)
  },
)

onMounted(() => {
  if (props.open) {
    rememberFocus()
    void nextTick(focusInput)
  }
})
</script>

<template>
  <Teleport to="body">
    <!-- 输入类弹层不响应背板点击：点到外面只是空点一下，不能把刚输入的内容丢掉 -->
    <div v-if="props.open" class="text-input-dialog" @keydown.esc.stop.prevent="onCancel">
      <div
        class="text-input-dialog__panel"
        role="dialog"
        aria-modal="true"
        :aria-labelledby="titleId"
      >
        <h2 :id="titleId" class="text-input-dialog__title">{{ props.title }}</h2>
        <label v-if="props.label" class="text-input-dialog__label" :for="inputId">
          {{ props.label }}
        </label>
        <input
          :id="inputId"
          ref="inputRef"
          v-model="value"
          class="text-input-dialog__input"
          type="text"
          :maxlength="props.maxlength"
          autocomplete="off"
          @keydown.enter.prevent="onConfirm"
        />
        <div class="text-input-dialog__actions">
          <button
            type="button"
            class="text-input-dialog__button text-input-dialog__button--cancel"
            @click="onCancel"
          >
            取消
          </button>
          <button
            type="button"
            class="text-input-dialog__button text-input-dialog__button--confirm"
            :disabled="!canConfirm"
            @click="onConfirm"
          >
            确定
          </button>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.text-input-dialog {
  position: fixed;
  inset: 0;
  z-index: 100;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
  background-color: rgba(20, 24, 30, 0.35);
}

.text-input-dialog__panel {
  width: min(420px, 100%);
  padding: 20px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background-color: var(--color-surface);
  box-shadow: 0 18px 48px rgba(20, 24, 30, 0.18);
}

.text-input-dialog__title {
  margin: 0 0 12px;
  font-size: var(--font-size-title);
  font-weight: 600;
}

.text-input-dialog__label {
  display: block;
  margin-bottom: 6px;
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
}

.text-input-dialog__input {
  width: 100%;
  padding: 8px 10px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: var(--color-bg);
  color: var(--color-text);
  font-size: var(--font-size-ui);
}

.text-input-dialog__input:focus {
  border-color: var(--color-accent);
  outline: none;
}

.text-input-dialog__actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 20px;
}

.text-input-dialog__button {
  padding: 7px 16px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  font-size: var(--font-size-ui);
}

.text-input-dialog__button--cancel {
  border-color: var(--color-border);
  background-color: transparent;
  color: var(--color-text-muted);
}

.text-input-dialog__button--cancel:hover {
  color: var(--color-text);
}

.text-input-dialog__button--confirm {
  background-color: var(--color-accent);
  color: var(--color-on-accent);
  font-weight: 600;
}

.text-input-dialog__button--confirm:hover:not(:disabled) {
  background-color: var(--color-accent-hover);
}

.text-input-dialog__button--confirm:disabled {
  cursor: not-allowed;
  opacity: 0.45;
}

@media (pointer: coarse) {
  .text-input-dialog__button {
    min-height: 44px;
    padding: 0 16px;
  }
}
</style>
