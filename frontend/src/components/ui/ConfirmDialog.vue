<script lang="ts">
/** 同一页面可能同时存在多个弹层，用模块级递增 id 保证 aria 关联不串 */
let dialogIdSeed = 0
</script>

<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'

const props = withDefaults(
  defineProps<{
    open: boolean
    title: string
    message: string
    confirmText?: string
    danger?: boolean
  }>(),
  {
    confirmText: '删除',
    danger: true,
  },
)

const emit = defineEmits<{ confirm: []; cancel: [] }>()

const uid = `confirm-dialog-${++dialogIdSeed}`
const titleId = `${uid}-title`
const messageId = `${uid}-message`

const cancelButtonRef = ref<HTMLButtonElement | null>(null)
/** 弹层打开前的焦点位置，关闭后还回去 */
let lastFocused: HTMLElement | null = null

function rememberFocus(): void {
  lastFocused = document.activeElement instanceof HTMLElement ? document.activeElement : null
}

function restoreFocus(): void {
  // 触发元素可能已经随删除一起消失，这时不乱抢焦点
  if (lastFocused?.isConnected) {
    lastFocused.focus()
  }
  lastFocused = null
}

function onCancel(): void {
  emit('cancel')
}

function onConfirm(): void {
  emit('confirm')
}

watch(
  () => props.open,
  (open) => {
    if (open) {
      rememberFocus()
      // 破坏性操作默认落在「取消」：误按回车不会直接删掉东西
      cancelButtonRef.value?.focus()
    } else {
      restoreFocus()
    }
  },
  // 等 v-if 把按钮渲染出来再聚焦，否则 ref 还是 null
  { flush: 'post' },
)

onMounted(() => {
  if (props.open) {
    rememberFocus()
    cancelButtonRef.value?.focus()
  }
})
</script>

<template>
  <Teleport to="body">
    <div v-if="props.open" class="confirm-dialog" @click.self="onCancel" @keydown.esc.stop.prevent="onCancel">
      <div
        class="confirm-dialog__panel"
        role="dialog"
        aria-modal="true"
        :aria-labelledby="titleId"
        :aria-describedby="messageId"
      >
        <h2 :id="titleId" class="confirm-dialog__title">{{ props.title }}</h2>
        <p :id="messageId" class="confirm-dialog__message">{{ props.message }}</p>
        <div class="confirm-dialog__actions">
          <button
            ref="cancelButtonRef"
            type="button"
            class="confirm-dialog__button confirm-dialog__button--cancel"
            @click="onCancel"
          >
            取消
          </button>
          <button
            type="button"
            class="confirm-dialog__button confirm-dialog__button--confirm"
            :class="props.danger ? 'confirm-dialog__button--danger' : 'confirm-dialog__button--primary'"
            @click="onConfirm"
          >
            {{ props.confirmText }}
          </button>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.confirm-dialog {
  position: fixed;
  inset: 0;
  z-index: 100;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
  background-color: rgba(20, 24, 30, 0.35);
}

.confirm-dialog__panel {
  width: min(420px, 100%);
  padding: 20px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background-color: var(--color-surface);
  box-shadow: 0 18px 48px rgba(20, 24, 30, 0.18);
}

.confirm-dialog__title {
  margin: 0 0 8px;
  font-size: var(--font-size-title);
  font-weight: 600;
}

.confirm-dialog__message {
  margin: 0;
  color: var(--color-text-muted);
  font-size: var(--font-size-ui);
  line-height: 1.7;
  overflow-wrap: anywhere;
}

.confirm-dialog__actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 20px;
}

.confirm-dialog__button {
  padding: 7px 16px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  font-size: var(--font-size-ui);
  transition:
    background-color 0.12s ease,
    border-color 0.12s ease;
}

.confirm-dialog__button--cancel {
  border-color: var(--color-border);
  background-color: transparent;
  color: var(--color-text-muted);
}

.confirm-dialog__button--cancel:hover {
  color: var(--color-text);
}

.confirm-dialog__button--danger {
  border-color: rgba(248, 113, 113, 0.45);
  background-color: rgba(248, 113, 113, 0.14);
  color: var(--color-danger);
}

.confirm-dialog__button--danger:hover {
  background-color: rgba(248, 113, 113, 0.22);
}

.confirm-dialog__button--primary {
  background-color: var(--color-accent);
  color: var(--color-on-accent);
  font-weight: 600;
}

.confirm-dialog__button--primary:hover {
  background-color: var(--color-accent-hover);
}

/* 触屏弹层按钮也按 44px 命中区走，桌面保持紧凑 */
@media (pointer: coarse) {
  .confirm-dialog__button {
    min-height: 44px;
    padding: 0 16px;
  }
}
</style>
