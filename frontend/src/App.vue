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
  <LoginPage v-else-if="auth.isReady" />
</template>
