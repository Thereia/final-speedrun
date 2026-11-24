<script setup lang="ts">
import { watch } from 'vue'
import AppShell from './views/AppShell.vue'
import LoginPage from './views/LoginPage.vue'
import { useAuthStore } from './stores/auth'
import { ACTIVE_NOTEBOOK_KEY } from './stores/notebooks'

const auth = useAuthStore()

/**
 * 登出时清掉工作区相关的本地状态。
 * 会话已合并进笔记本，所以只有 `notebook_active_id` 一个键；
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
  <LoginPage v-if="!auth.isLoggedIn" />
  <AppShell v-else />
</template>
