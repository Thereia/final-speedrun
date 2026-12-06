<script setup lang="ts">
import { onMounted, watch } from 'vue'
import LoginPage from './views/LoginPage.vue'
import { useAuthStore } from './stores/auth'
import { ACTIVE_NOTEBOOK_KEY } from './stores/notebooks'

const auth = useAuthStore()

// 先问后端「这里要不要登录」：本地形态不要求登录，直接进工作台。
// 问完之前两样都不画，避免登录页闪一下又跳走。
onMounted(() => {
  void auth.loadRuntime()
})

/**
 * 登出时清掉工作区相关的本地状态。
 * 工作区只有 `notebook_active_id` 一个键；
 * 上一个用户点开的是哪一本，不能留给下一个用户继续用。
 */
function retryRuntime(): void {
  void auth.loadRuntime()
}

function clearWorkspaceState(): void {
  if (typeof localStorage === 'undefined') {
    return
  }
  localStorage.removeItem(ACTIVE_NOTEBOOK_KEY)
}

watch(
  () => auth.isLoggedIn,
  (loggedIn) => {
    if (!loggedIn) {
      clearWorkspaceState()
    }
  },
)
</script>

<template>
  <router-view v-if="auth.isLoggedIn" />
  <LoginPage v-else-if="auth.isReady && !auth.runtimeFailed" />
  <div v-else-if="auth.runtimeFailed" class="boot" role="alert">
    <p class="boot__title">连不上后端</p>
    <p class="boot__hint">
      请求没成功（可能是刚启动还没就绪，或者被限流）。这不代表需要登录。
    </p>
    <button type="button" class="boot__retry" @click="retryRuntime">重试</button>
  </div>
</template>

<style scoped>
.boot {
  display: flex;
  flex-direction: column;
  gap: 8px;
  align-items: center;
  justify-content: center;
  height: 100%;
  color: var(--color-text-muted);
  font-size: 13px;
}

.boot__title {
  margin: 0;
  color: var(--color-text);
  font-size: 15px;
  font-weight: 600;
}

.boot__hint {
  margin: 0;
  max-width: 360px;
  text-align: center;
  line-height: 1.6;
}

.boot__retry {
  padding: 6px 16px;
  border: 1px solid var(--color-accent);
  border-radius: var(--radius-sm);
  background-color: var(--color-surface);
  color: var(--color-link);
  font-size: 13px;
}
</style>
