<template>
  <div class="login">
    <div class="login__card">
      <header class="login__brand">
        <h1 class="login__title">Final Speedrun</h1>
        <p class="login__subtitle">多路径智能学习助手</p>
      </header>

      <div class="login__tabs" role="tablist" aria-label="登录或注册">
        <button
          type="button"
          role="tab"
          :aria-selected="mode === 'login'"
          :class="{ 'login__tab--active': mode === 'login' }"
          @click="mode = 'login'"
        >
          登录
        </button>
        <button
          type="button"
          role="tab"
          :aria-selected="mode === 'register'"
          :class="{ 'login__tab--active': mode === 'register' }"
          @click="mode = 'register'"
        >
          注册
        </button>
      </div>

      <form class="login__form" @submit.prevent="handleSubmit">
        <label class="login__field">
          <span class="login__label">用户名</span>
          <input
            v-model.trim="username"
            type="text"
            autocomplete="username"
            placeholder="3-50 位字母、数字、_ 或 -"
            required
          />
        </label>

        <label class="login__field">
          <span class="login__label">密码</span>
          <input
            v-model="password"
            type="password"
            :autocomplete="mode === 'login' ? 'current-password' : 'new-password'"
            :placeholder="mode === 'login' ? '请输入密码' : '至少 8 位'"
            required
          />
        </label>

        <p v-if="error" class="login__error" role="alert">{{ error }}</p>

        <p v-if="auth.notice" class="login__notice" role="status">{{ auth.notice }}</p>

        <button class="login__submit" type="submit" :disabled="loading">
          {{ loading ? '处理中…' : mode === 'login' ? '登录' : '注册并登录' }}
        </button>
      </form>

      <p class="login__hint">
        {{ mode === 'login' ? '还没有账号？切到「注册」创建。' : '注册成功后会直接登录。' }}
      </p>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import { useAuthStore } from '../stores/auth'

const auth = useAuthStore()
const mode = ref<'login' | 'register'>('login')
const username = ref('')
const password = ref('')
const error = ref('')
const loading = ref(false)

/**
 * 后端校验器（Pydantic）抛 ValueError / AssertionError 时，422 detail 里的 msg
 * 会被框架加上 `Value error, ` / `Assertion failed, ` 前缀。这是实现细节，
 * 不该出现在界面上，否则用户看到「Value error, password 至少 8 位」只会困惑。
 * 文案本身仍以后端为准，这里只剥前缀，不重写内容。
 */
const FRAMEWORK_ERROR_PREFIX = /^(?:Value error|Assertion failed),\s*/i

function stripFrameworkPrefix(message: string): string {
  return message.trim().replace(FRAMEWORK_ERROR_PREFIX, '')
}

async function handleSubmit(): Promise<void> {
  if (loading.value) {
    return
  }
  error.value = ''
  loading.value = true
  try {
    if (mode.value === 'login') {
      await auth.login(username.value, password.value)
    } else {
      await auth.register(username.value, password.value)
    }
    // 成功后 App.vue 依据 isLoggedIn 自动切到 Home，无需手动跳转
  } catch (e) {
    // axios 拦截器已把后端 {code,message,trace_id} 收敛成 ApiRequestError；
    // 这里再剥掉框架前缀，用户只看到校验器自己的那句话
    const raw = e instanceof Error ? e.message : '操作失败，请重试'
    error.value = stripFrameworkPrefix(raw) || '操作失败，请重试'
  } finally {
    loading.value = false
  }
}
</script>

<style scoped>
.login {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 100%;
  padding: 24px;
  background:
    radial-gradient(circle at 20% 0%, rgba(47, 102, 144, 0.06), transparent 45%),
    var(--color-bg);
}

.login__card {
  display: flex;
  flex-direction: column;
  gap: 20px;
  width: 100%;
  max-width: 360px;
  padding: 28px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background-color: var(--color-surface);
  box-shadow: var(--shadow-overlay);
}

.login__brand {
  text-align: center;
}

.login__title {
  margin: 0;
  font-size: 22px;
  font-weight: 650;
  letter-spacing: 0.2px;
  color: var(--color-text);
}

.login__subtitle {
  margin: 6px 0 0;
  font-size: 13px;
  color: var(--color-text-muted);
}

.login__tabs {
  display: flex;
  gap: 8px;
}

.login__tabs button {
  flex: 1;
  padding: 8px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--color-text-muted);
  transition:
    border-color 0.15s ease,
    color 0.15s ease,
    background-color 0.15s ease;
}

.login__tabs button:hover {
  color: var(--color-text);
}

.login__tabs .login__tab--active {
  border-color: var(--color-accent);
  background-color: var(--color-accent-soft);
  color: var(--color-accent);
}

.login__form {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.login__field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.login__label {
  font-size: 12px;
  color: var(--color-text-muted);
}

.login__field input {
  padding: 10px 12px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: var(--color-bg);
  color: var(--color-text);
  outline: none;
  transition: border-color 0.15s ease;
}

.login__field input::placeholder {
  color: var(--color-text-faint);
}

.login__field input:focus {
  border-color: var(--color-accent);
}

.login__error {
  margin: 0;
  font-size: 13px;
  color: var(--color-danger);
}

/* 改密 / 删号这类「成功但需要你知道」的提示：中性蓝，不与错误抢颜色 */
.login__notice {
  margin: 0;
  padding: 8px 10px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: var(--color-surface-2);
  font-size: var(--font-size-ui);
  color: var(--color-text);
}

.login__submit {
  padding: 10px;
  border: none;
  border-radius: var(--radius-sm);
  background-color: var(--color-accent);
  color: var(--color-on-accent);
  font-weight: 600;
  transition: opacity 0.15s ease;
}

.login__submit:hover:not(:disabled) {
  opacity: 0.92;
}

.login__submit:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.login__hint {
  margin: 0;
  text-align: center;
  font-size: 12px;
  color: var(--color-text-muted);
}

/* 触屏才放大命中区域：桌面保持现在的视觉尺寸 */
@media (pointer: coarse) {
  .login__tabs button {
    min-height: 44px;
    padding: 0 8px;
  }

  .login__field input {
    min-height: 44px;
  }

  .login__submit {
    min-height: 44px;
  }
}
</style>
