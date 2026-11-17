<script setup lang="ts">
import { ref, watch } from 'vue'
import { useAuthStore } from './stores/auth'
import LoginPage from './views/LoginPage.vue'
import NotebookWorkspace from './views/NotebookWorkspace.vue'
import NotebooksHome from './views/NotebooksHome.vue'

const auth = useAuthStore()

/** 当前打开的笔记本：刷新页面后回到同一本，而不是掉回列表 */
const ACTIVE_NOTEBOOK_KEY = 'notebook_active_id'

function readActiveNotebookId(): string | null {
  return typeof localStorage === 'undefined'
    ? null
    : localStorage.getItem(ACTIVE_NOTEBOOK_KEY)
}

function persistActiveNotebook(notebookId: string | null): void {
  if (typeof localStorage === 'undefined') {
    return
  }
  if (notebookId) {
    localStorage.setItem(ACTIVE_NOTEBOOK_KEY, notebookId)
  } else {
    localStorage.removeItem(ACTIVE_NOTEBOOK_KEY)
  }
}

/**
 * 项目没装 vue-router，用组件内状态做一级切换：
 * 登录后落在笔记本列表；点开某本进入工作区，返回时回到列表。
 */
const activeNotebookId = ref<string | null>(readActiveNotebookId())

function openNotebook(notebookId: string): void {
  activeNotebookId.value = notebookId
  persistActiveNotebook(notebookId)
}

function backToNotebooks(): void {
  activeNotebookId.value = null
  persistActiveNotebook(null)
}

/** 登出时清掉工作区相关的本地状态：当前笔记本、各笔记本上次打开的会话 */
function clearWorkspaceState(): void {
  persistActiveNotebook(null)
  if (typeof localStorage === 'undefined') {
    return
  }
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
      activeNotebookId.value = null
      clearWorkspaceState()
    }
  },
)
</script>

<template>
  <LoginPage v-if="!auth.isLoggedIn" />
  <NotebookWorkspace
    v-else-if="activeNotebookId"
    :notebook-id="activeNotebookId"
    @back="backToNotebooks"
  />
  <NotebooksHome v-else @open="openNotebook" />
</template>
