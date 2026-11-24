<script setup lang="ts">
import { watch } from 'vue'
import AppShell from './views/AppShell.vue'
import LoginPage from './views/LoginPage.vue'
import { useAuthStore } from './stores/auth'

const auth = useAuthStore()

/** 登出时清掉工作区相关的本地状态：当前笔记本、各笔记本上次打开的会话 */
function clearWorkspaceState(): void {
  if (typeof localStorage === 'undefined') {
    return
  }
  localStorage.removeItem('notebook_active_id')
  const conversationKeys: string[] = []
  for (let index = 0; index < localStorage.length; index += 1) {
    const key = localStorage.key(index)
    if (key && key.startsWith('chat_conversation_id:')) {
      conversationKeys.push(key)
    }
  }
  conversationKeys.forEach((key) => localStorage.removeItem(key))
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
