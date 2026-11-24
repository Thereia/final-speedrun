<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import ChatBox from '../components/ChatBox/index.vue'
import SessionList from '../components/ChatBox/SessionList.vue'
import FilePanel from '../components/FilePanel/index.vue'
import SourceViewer from '../components/SourceViewer/index.vue'
import AccountDialog from '../components/ui/AccountDialog.vue'
import { useAuthStore } from '../stores/auth'
import { useNotebooksStore } from '../stores/notebooks'
import { usePreviewStore } from '../stores/preview'

/** 一个都没有时自动建的本；「新会话」新建空本用另一个名字 */
const DEFAULT_NOTEBOOK_TITLE = '我的笔记本'
const NEW_SESSION_TITLE = '新的会话'

const auth = useAuthStore()
const notebooksStore = useNotebooksStore()
const previewStore = usePreviewStore()

/** 当前打开的笔记本只有 store 里这一份；这里只是只读视图 */
const activeNotebookId = computed<string | null>(() => notebooksStore.currentNotebookId)

const sideCollapsed = ref(false)
const accountMenuOpen = ref(false)
const isAccountOpen = ref(false)

const initial = computed(() => (auth.username || '?').slice(0, 1).toUpperCase())

const notebookNotice = computed(() => {
  if (activeNotebookId.value || notebooksStore.isLoadingList) {
    return ''
  }
  return notebooksStore.errorMessage ?? '还没有可用的笔记本'
})

function openNotebook(notebookId: string): void {
  void notebooksStore.openNotebook(notebookId)
}

/** 「新会话」= 新建一个空笔记本，创建后直接进入 */
async function newSession(): Promise<void> {
  const created = await notebooksStore.createNotebook(NEW_SESSION_TITLE)
  if (created) {
    await notebooksStore.openNotebook(created.notebook_id)
  }
}

function renameNotebook(notebookId: string, title: string): void {
  void notebooksStore.renameNotebook(notebookId, title)
}

function pinNotebook(notebookId: string, pinned: boolean): void {
  void notebooksStore.setPinned(notebookId, pinned)
}

function archiveNotebook(notebookId: string, archived: boolean): void {
  void notebooksStore.setArchived(notebookId, archived)
}

function removeNotebook(notebookId: string): void {
  void notebooksStore.deleteNotebook(notebookId)
}

function openAccount(): void {
  accountMenuOpen.value = false
  isAccountOpen.value = true
}

function logout(): void {
  accountMenuOpen.value = false
  auth.logout()
}

onMounted(async () => {
  await notebooksStore.fetchNotebooks()
  const known = notebooksStore.notebooks.map((notebook) => notebook.notebook_id)
  // 刷新后回到同一本；本地记的那本已被删（或不是我的）就清掉指针
  const stored = notebooksStore.currentNotebookId
  if (stored && known.includes(stored)) {
    await notebooksStore.openNotebook(stored)
    return
  }
  if (stored) {
    notebooksStore.clearCurrent()
  }
  if (notebooksStore.notebooks.length > 0) {
    // 没有记录「上次打开的笔记本」时，直接进第一个：不留入口页
    await notebooksStore.openNotebook(notebooksStore.notebooks[0].notebook_id)
    return
  }
  // 一个都没有：直接在问答页里建一个默认本，用户不用先过一道「新建」流程
  const created = await notebooksStore.createNotebook(DEFAULT_NOTEBOOK_TITLE)
  if (created) {
    await notebooksStore.openNotebook(created.notebook_id)
  }
})

// 切本时关掉右栏原文：新一本不该还挂着上一本的文件
watch(activeNotebookId, () => {
  previewStore.close()
})

watch(
  () => auth.isLoggedIn,
  (loggedIn) => {
    if (!loggedIn) {
      notebooksStore.clearCurrent()
      previewStore.close()
    }
  },
)
</script>

<template>
  <div class="shell">
    <header class="shell__top">
      <div class="shell__brand">
        <b>Final Speedrun</b>
        <span>资料优先的学习助手</span>
      </div>

      <div class="shell__right">
        <button
          type="button"
          class="shell__collapse"
          :class="{ 'shell__collapse--on': sideCollapsed }"
          title="折叠/展开右栏"
          aria-label="折叠或展开右栏"
          @click="sideCollapsed = !sideCollapsed"
        >
          ▤
        </button>
        <div class="account">
          <button
            type="button"
            class="account__trigger"
            :aria-expanded="accountMenuOpen"
            aria-label="账户菜单"
            @click="accountMenuOpen = !accountMenuOpen"
          >
            <span class="account__avatar">{{ initial }}</span>
          </button>
          <template v-if="accountMenuOpen">
            <div class="menu-backdrop" @click="accountMenuOpen = false" />
            <div class="account__menu">
              <button type="button" class="account__item" @click="openAccount">账号设置</button>
              <button type="button" class="account__item account__item--danger" @click="logout">
                退出登录
              </button>
            </div>
          </template>
        </div>
      </div>
    </header>

    <p v-if="notebookNotice" class="shell__notice" role="alert">
      {{ notebookNotice }}
      <button type="button" class="shell__notice-action" @click="newSession">新建会话</button>
    </p>

    <div class="shell__body">
      <aside class="shell__rail" aria-label="会话">
        <SessionList
          :notebooks="notebooksStore.notebooks"
          :active-notebook-id="activeNotebookId"
          :loading="notebooksStore.isLoadingList"
          @select="openNotebook"
          @create="newSession"
          @rename="renameNotebook"
          @pin="pinNotebook"
          @archive="archiveNotebook"
          @remove="removeNotebook"
        />
      </aside>

      <main class="shell__main">
        <template v-if="activeNotebookId">
          <div class="shell__tabs">
            <button type="button" class="shell__tab shell__tab--active">对话</button>
            <button
              type="button"
              class="shell__tab"
              disabled
              title="产物管线未实现，这里先占位"
            >
              题目集
            </button>
          </div>
          <ChatBox />
        </template>
      </main>

      <aside
        v-if="activeNotebookId"
        class="shell__side"
        :class="{ 'shell__side--preview': previewStore.isOpen, 'shell__side--collapsed': sideCollapsed }"
        aria-label="资料与原文"
      >
        <FilePanel :notebook-id="activeNotebookId" />
        <SourceViewer v-if="previewStore.isOpen" />
      </aside>
    </div>
  </div>

  <AccountDialog :open="isAccountOpen" @close="isAccountOpen = false" />
</template>

<style scoped>
.shell {
  display: flex;
  flex-direction: column;
  height: 100%;
  background-color: var(--color-bg);
}

.shell__top {
  display: flex;
  flex: none;
  align-items: center;
  gap: 16px;
  min-height: 54px;
  padding: 0 16px;
  border-bottom: 1px solid var(--color-border);
  background-color: var(--color-surface);
}

.shell__brand {
  display: flex;
  align-items: baseline;
  gap: 10px;
}

.shell__brand b {
  font-size: 15px;
  font-weight: 600;
}

.shell__brand span {
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
}

.menu-backdrop {
  position: fixed;
  inset: 0;
  z-index: 20;
}

.shell__right {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-left: auto;
}

.account {
  position: relative;
}

.account__trigger {
  padding: 2px;
  border-radius: 50%;
}

.account__avatar {
  display: grid;
  width: 28px;
  height: 28px;
  place-items: center;
  border-radius: 50%;
  background-color: var(--color-accent);
  color: var(--color-on-accent);
  font-size: 12px;
  font-weight: 700;
}

.account__menu {
  position: absolute;
  top: calc(100% + 8px);
  right: 0;
  z-index: 30;
  min-width: 160px;
  padding: 6px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background-color: var(--color-surface);
  box-shadow: 0 18px 40px rgba(0, 0, 0, 0.35);
}

.account__item {
  display: block;
  width: 100%;
  padding: 7px 10px;
  border-radius: var(--radius-sm);
  font-size: var(--font-size-ui);
  text-align: left;
}

.account__item:hover {
  background-color: var(--color-surface-2);
}

.account__item--danger {
  color: var(--color-danger);
}

.shell__body {
  display: grid;
  flex: 1;
  grid-template-columns: 264px minmax(0, 1fr) 430px;
  min-height: 0;
}

.shell__rail {
  display: flex;
  flex-direction: column;
  min-height: 0;
  overflow: hidden;
  border-right: 1px solid var(--color-border);
  background-color: var(--color-surface);
}

.shell__main {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
}

/* 没开原文：资料自己占满整列；开了原文：资料约 40%，剩下给原文 */
.shell__side :deep(.file-panel) {
  flex: 1 1 auto;
  min-height: 0;
}

.shell__side--preview :deep(.file-panel) {
  flex: 0 1 40%;
  max-height: 40%;
}

.shell__side {
  display: flex;
  flex-direction: column;
  min-height: 0;
  overflow: hidden;
  border-left: 1px solid var(--color-border);
  background-color: var(--color-surface);
}

/* 没有笔记本时只在顶栏下方留一条提示，不再有独立引导页 */
.shell__notice {
  display: flex;
  flex: none;
  align-items: center;
  gap: 10px;
  margin: 0;
  padding: 6px 18px;
  border-bottom: 1px solid var(--color-border);
  background-color: var(--color-surface-2);
  color: var(--color-text-muted);
  font-size: var(--font-size-ui);
}

.shell__notice-action {
  padding: 2px 8px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  color: var(--color-text);
  font-size: var(--font-size-aux);
}

.shell__notice-action:hover {
  border-color: var(--color-accent);
}

.shell__collapse {
  width: 32px;
  height: 32px;
  border-radius: 8px;
  color: var(--color-text-muted);
  font-size: 14px;
}

.shell__collapse:hover,
.shell__collapse--on {
  background-color: var(--color-surface-2);
  color: var(--color-text);
}

.shell__tabs {
  display: flex;
  flex: none;
  gap: 2px;
  padding: 6px 12px 0;
  border-bottom: 1px solid var(--color-border);
  background-color: var(--color-surface-2);
}

.shell__tab {
  padding: 7px 12px 8px;
  border: 1px solid transparent;
  border-bottom: 0;
  border-radius: 8px 8px 0 0;
  color: var(--color-text-muted);
  font-size: 12.5px;
}

.shell__tab:hover:not(:disabled) {
  background-color: var(--color-surface-3);
  color: var(--color-text);
}

.shell__tab--active {
  position: relative;
  top: 1px;
  border-color: var(--color-border);
  background-color: var(--color-bg);
  color: var(--color-text);
}

.shell__tab:disabled {
  cursor: not-allowed;
  opacity: 0.55;
}

.shell__side--collapsed {
  display: none;
}

@media (max-width: 1200px) {
  .shell__body {
    grid-template-columns: 260px minmax(0, 1fr);
  }

  .shell__side {
    display: none;
  }

  /* 窄屏不再把右栏藏死：点引用时以抽屉形式盖在右侧，关掉就退回两栏 */
  .shell__side--preview {
    position: fixed;
    top: 54px;
    right: 0;
    bottom: 0;
    z-index: 40;
    display: flex;
    width: min(520px, 92vw);
    border-left: 1px solid var(--color-border);
    box-shadow: -16px 0 40px rgba(20, 24, 30, 0.18);
  }

  .shell__side--preview :deep(.file-panel) {
    display: none;
  }
}

@media (max-width: 900px) {
  .shell__body {
    grid-template-columns: minmax(0, 1fr);
  }

  .shell__rail {
    display: none;
  }
}
</style>
