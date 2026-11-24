<script lang="ts">
/** 同一页面可能同时存在多个弹层，用模块级递增 id 保证 aria 关联不串 */
let dialogIdSeed = 0
</script>

<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import ConfirmDialog from './ConfirmDialog.vue'
import { useAuthStore } from '../../stores/auth'

const props = defineProps<{ open: boolean }>()

const emit = defineEmits<{ close: [] }>()

const auth = useAuthStore()

const uid = `account-dialog-${++dialogIdSeed}`
const titleId = `${uid}-title`
const oldPasswordId = `${uid}-old-password`
const newPasswordId = `${uid}-new-password`
const confirmPasswordId = `${uid}-confirm-password`
const deletePasswordId = `${uid}-delete-password`

/** 修改密码表单 */
const oldPassword = ref('')
const newPassword = ref('')
const confirmPassword = ref('')
/** 删除账号表单：危险区单独要一次当前密码 */
const deletePassword = ref('')

const errorMessage = ref('')
const statusMessage = ref('')
const isSubmittingPassword = ref(false)
const isDeleting = ref(false)
/** 删除账号的二次确认是否打开 */
const isConfirmingDelete = ref(false)

const firstInputRef = ref<HTMLInputElement | null>(null)
/** 弹层打开前的焦点位置，关闭后还回去 */
let lastFocused: HTMLElement | null = null

const newPasswordTooShort = computed(
  () => newPassword.value.length > 0 && newPassword.value.length < 8,
)
const newPasswordEqualsOld = computed(
  () => newPassword.value.length > 0 && newPassword.value === oldPassword.value,
)
const confirmMismatch = computed(
  () => confirmPassword.value.length > 0 && confirmPassword.value !== newPassword.value,
)

/** 规则在本地就拦住：新密码 ≥8 位、两次一致、且不与旧密码相同 */
const canSubmitPassword = computed(
  () =>
    !isSubmittingPassword.value &&
    oldPassword.value.length > 0 &&
    newPassword.value.length >= 8 &&
    confirmPassword.value === newPassword.value &&
    newPassword.value !== oldPassword.value,
)

/** 没输当前密码就不让点「删除账号」，避免弹了确认框才发现是空的 */
const canDelete = computed(() => !isDeleting.value && deletePassword.value.length > 0)

function rememberFocus(): void {
  lastFocused = document.activeElement instanceof HTMLElement ? document.activeElement : null
}

function restoreFocus(): void {
  // 触发元素可能已经随页面切换消失，这时不乱抢焦点
  if (lastFocused?.isConnected) {
    lastFocused.focus()
  }
  lastFocused = null
}

function resetForms(): void {
  oldPassword.value = ''
  newPassword.value = ''
  confirmPassword.value = ''
  deletePassword.value = ''
  errorMessage.value = ''
  statusMessage.value = ''
  isConfirmingDelete.value = false
}

function onOpen(): void {
  resetForms()
  rememberFocus()
  void nextTick(() => firstInputRef.value?.focus())
}

function onClose(): void {
  // 请求在飞的时候不允许关闭：按钮状态会和弹层一起丢，重开时看着像没执行
  if (isSubmittingPassword.value || isDeleting.value) {
    return
  }
  emit('close')
}

function onEscape(): void {
  if (isConfirmingDelete.value) {
    return
  }
  onClose()
}

async function submitPassword(): Promise<void> {
  if (!canSubmitPassword.value) {
    return
  }
  errorMessage.value = ''
  statusMessage.value = ''
  isSubmittingPassword.value = true
  try {
    await auth.changePassword(oldPassword.value, newPassword.value)
    // 后端已吊销所有已签发的 access token，本地登录态必须一起清掉。
    // 提示交给登录页展示：logout() 会立刻卸载本弹层，写在这里等于没写。
    statusMessage.value = '密码已修改，请重新登录'
    auth.logout('密码已修改，请重新登录')
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '修改密码失败，请稍后重试'
  } finally {
    isSubmittingPassword.value = false
  }
}

function askDelete(): void {
  if (!canDelete.value) {
    return
  }
  errorMessage.value = ''
  statusMessage.value = ''
  isConfirmingDelete.value = true
}

function cancelDelete(): void {
  isConfirmingDelete.value = false
}

async function confirmDelete(): Promise<void> {
  if (!canDelete.value) {
    return
  }
  isConfirmingDelete.value = false
  errorMessage.value = ''
  statusMessage.value = ''
  isDeleting.value = true
  try {
    await auth.deleteAccount(deletePassword.value)
    auth.logout('账号已删除')
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '删除账号失败，请稍后重试'
  } finally {
    isDeleting.value = false
  }
}

watch(
  () => props.open,
  (open) => {
    if (open) {
      onOpen()
    } else {
      restoreFocus()
    }
  },
  // 等 v-if 把输入框渲染出来再聚焦，否则 ref 还是 null
  { flush: 'post' },
)

onMounted(() => {
  if (props.open) {
    onOpen()
  }
})
</script>

<template>
  <Teleport to="body">
    <div v-if="props.open" class="account-dialog" @keydown.esc.stop.prevent="onEscape">
      <div
        class="account-dialog__panel"
        role="dialog"
        aria-modal="true"
        :aria-labelledby="titleId"
      >
        <div class="account-dialog__header">
          <h2 :id="titleId" class="account-dialog__title">账号设置</h2>
          <button
            type="button"
            class="account-dialog__close"
            aria-label="关闭账号设置"
            @click="onClose"
          >
            ×
          </button>
        </div>

        <p v-if="errorMessage" class="account-dialog__error" role="alert">
          {{ errorMessage }}
        </p>
        <p v-if="statusMessage" class="account-dialog__status" role="status">
          {{ statusMessage }}
        </p>

        <form class="account-dialog__section" @submit.prevent="submitPassword">
          <h3 class="account-dialog__section-title">修改密码</h3>
          <p class="account-dialog__hint">修改成功后，所有设备上的登录都会失效，需要重新登录。</p>

          <label class="account-dialog__label" :for="oldPasswordId">当前密码</label>
          <input
            :id="oldPasswordId"
            ref="firstInputRef"
            v-model="oldPassword"
            class="account-dialog__input"
            name="old_password"
            type="password"
            autocomplete="current-password"
          />

          <label class="account-dialog__label" :for="newPasswordId">新密码</label>
          <input
            :id="newPasswordId"
            v-model="newPassword"
            class="account-dialog__input"
            name="new_password"
            type="password"
            autocomplete="new-password"
          />
          <p v-if="newPasswordTooShort" class="account-dialog__field-error">新密码至少 8 位</p>
          <p v-else-if="newPasswordEqualsOld" class="account-dialog__field-error">
            新密码不能与当前密码相同
          </p>

          <label class="account-dialog__label" :for="confirmPasswordId">确认新密码</label>
          <input
            :id="confirmPasswordId"
            v-model="confirmPassword"
            class="account-dialog__input"
            name="confirm_password"
            type="password"
            autocomplete="new-password"
          />
          <p v-if="confirmMismatch" class="account-dialog__field-error">两次输入的新密码不一致</p>

          <div class="account-dialog__actions">
            <button
              type="submit"
              class="account-dialog__button account-dialog__button--primary"
              :disabled="!canSubmitPassword"
            >
              {{ isSubmittingPassword ? '修改中…' : '修改密码' }}
            </button>
          </div>
        </form>

        <form
          class="account-dialog__section account-dialog__section--danger"
          @submit.prevent="askDelete"
        >
          <h3 class="account-dialog__section-title">删除账号</h3>
          <p class="account-dialog__hint">
            账号下的笔记本、文件和对话都会一并删除，且无法恢复。删除前需要再输入一次当前密码。
          </p>

          <label class="account-dialog__label" :for="deletePasswordId">当前密码</label>
          <input
            :id="deletePasswordId"
            v-model="deletePassword"
            class="account-dialog__input"
            name="delete_password"
            type="password"
            autocomplete="current-password"
          />

          <div class="account-dialog__actions">
            <button
              type="submit"
              class="account-dialog__button account-dialog__button--danger"
              :disabled="!canDelete"
            >
              {{ isDeleting ? '删除中…' : '删除账号' }}
            </button>
          </div>
        </form>
      </div>
    </div>
  </Teleport>

  <ConfirmDialog
    :open="isConfirmingDelete"
    title="删除账号"
    message="确定删除账号吗？账号下的笔记本、文件和对话都会一并删除，且无法恢复。"
    confirm-text="删除账号"
    @confirm="confirmDelete"
    @cancel="cancelDelete"
  />
</template>

<style scoped>
.account-dialog {
  position: fixed;
  inset: 0;
  z-index: 100;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
  background-color: var(--color-overlay);
}

.account-dialog__panel {
  width: min(440px, 100%);
  max-height: calc(100vh - 40px);
  padding: 20px;
  overflow-y: auto;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background-color: var(--color-surface);
  box-shadow: var(--shadow-overlay);
}

.account-dialog__header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.account-dialog__title {
  margin: 0;
  font-size: var(--font-size-title);
  font-weight: 600;
}

.account-dialog__close {
  margin: -4px -6px 0 0;
  padding: 0 6px;
  border: none;
  background: transparent;
  color: var(--color-text-muted);
  font-size: 20px;
  line-height: 1;
}

.account-dialog__close:hover {
  color: var(--color-text);
}

.account-dialog__error,
.account-dialog__status {
  margin: 12px 0 0;
  padding: 8px 12px;
  border-radius: var(--radius-sm);
  font-size: var(--font-size-ui);
  overflow-wrap: anywhere;
}

.account-dialog__error {
  border: 1px solid var(--color-danger-border);
  background-color: var(--color-danger-soft);
  color: var(--color-danger);
}

.account-dialog__status {
  border: 1px solid var(--color-success-border);
  background-color: var(--color-success-soft);
  color: var(--color-success);
}

.account-dialog__section {
  margin-top: 20px;
  padding-top: 16px;
  border-top: 1px solid var(--color-border);
}

.account-dialog__section-title {
  margin: 0 0 4px;
  font-size: var(--font-size-ui);
  font-weight: 600;
}

.account-dialog__hint {
  margin: 0 0 12px;
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
  line-height: 1.6;
}

.account-dialog__label {
  display: block;
  margin-bottom: 6px;
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
}

.account-dialog__input {
  width: 100%;
  margin-bottom: 12px;
  padding: 8px 10px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: var(--color-bg);
  color: var(--color-text);
  font-size: var(--font-size-ui);
}

.account-dialog__input:focus {
  border-color: var(--color-accent);
  outline: none;
}

.account-dialog__field-error {
  margin: -6px 0 12px;
  color: var(--color-danger);
  font-size: var(--font-size-aux);
}

.account-dialog__actions {
  display: flex;
  justify-content: flex-end;
  margin-top: 4px;
}

.account-dialog__button {
  padding: 7px 16px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  font-size: var(--font-size-ui);
  transition:
    background-color 0.12s ease,
    border-color 0.12s ease;
}

.account-dialog__button:disabled {
  cursor: not-allowed;
  opacity: 0.45;
}

.account-dialog__button--primary {
  background-color: var(--color-accent);
  color: var(--color-on-accent);
  font-weight: 600;
}

.account-dialog__button--primary:hover:not(:disabled) {
  background-color: var(--color-accent-hover);
}

.account-dialog__section--danger {
  border-top-color: var(--color-danger-border);
}

.account-dialog__button--danger {
  border-color: var(--color-danger-border);
  background-color: var(--color-danger-soft);
  color: var(--color-danger);
}

.account-dialog__button--danger:hover:not(:disabled) {
  background-color: var(--color-danger-soft-strong);
}

/* 触屏弹层按钮、输入框也按 44px 命中区走，桌面保持紧凑 */
@media (pointer: coarse) {
  .account-dialog__close,
  .account-dialog__button {
    min-width: 44px;
    min-height: 44px;
    padding: 0 16px;
  }

  .account-dialog__close {
    padding: 0;
  }

  .account-dialog__input {
    min-height: 44px;
  }
}
</style>
