<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import ChatBox from '../components/ChatBox/index.vue'
import ConversationList from '../components/ChatBox/ConversationList.vue'
import FilePanel from '../components/FilePanel/index.vue'
import AccountDialog from '../components/ui/AccountDialog.vue'
import ConfirmDialog from '../components/ui/ConfirmDialog.vue'
import TextInputDialog from '../components/ui/TextInputDialog.vue'
import { useAuthStore } from '../stores/auth'
import { useChatStore } from '../stores/chat'
import { useNotebooksStore } from '../stores/notebooks'
import type { NotebookSummary } from '../api/notebooks'

/** 当前打开的笔记本：刷新页面后回到同一本，而不是回到空壳 */
const ACTIVE_NOTEBOOK_KEY = 'notebook_active_id'

const auth = useAuthStore()
const notebooksStore = useNotebooksStore()
const chatStore = useChatStore()

const activeNotebookId = ref<string | null>(
  typeof localStorage === 'undefined' ? null : localStorage.getItem(ACTIVE_NOTEBOOK_KEY),
)

const menuOpen = ref(false)
const accountMenuOpen = ref(false)
const isAccountOpen = ref(false)

const createOpen = ref(false)
const renameTarget = ref<NotebookSummary | null>(null)
const deleteTarget = ref<NotebookSummary | null>(null)

const initial = computed(() => (auth.username || '?').slice(0, 1).toUpperCase())

const activeTitle = computed(() => {
  if (!activeNotebookId.value) {
    return ''
  }
  const summary = notebooksStore.notebooks.find(
    (notebook) => notebook.notebook_id === activeNotebookId.value,
  )
  return notebooksStore.currentNotebook?.title ?? summary?.title ?? '笔记本'
})

const deleteMessage = computed(() =>
  deleteTarget.value
    ? `确定删除笔记本「${deleteTarget.value.title}」吗？笔记本内的文件会一并移除。`
    : '',
)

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

function openNotebook(notebookId: string): void {
  menuOpen.value = false
  activeNotebookId.value = notebookId
}

function startCreate(): void {
  menuOpen.value = false
  createOpen.value = true
}

async function onCreateConfirm(title: string): Promise<void> {
  createOpen.value = false
  const created = await notebooksStore.createNotebook(title)
  if (created) {
    openNotebook(created.notebook_id)
  }
}

function startRename(notebook: NotebookSummary): void {
  menuOpen.value = false
  renameTarget.value = notebook
}

async function onRenameConfirm(title: string): Promise<void> {
  const target = renameTarget.value
  renameTarget.value = null
  if (!target || title.trim().length === 0) {
    return
  }
  await notebooksStore.renameNotebook(target.notebook_id, title)
}

function startDelete(notebook: NotebookSummary): void {
  menuOpen.value = false
  deleteTarget.value = notebook
}

async function onDeleteConfirm(): Promise<void> {
  const target = deleteTarget.value
  deleteTarget.value = null
  if (!target) {
    return
  }
  const removed = await notebooksStore.deleteNotebook(target.notebook_id)
  if (removed && activeNotebookId.value === target.notebook_id) {
    activeNotebookId.value = null
  }
}

function selectConversation(conversationId: string): void {
  void chatStore.selectConversation(conversationId)
}

function newConversation(): void {
  chatStore.startNewConversation()
}

function renameConversation(conversationId: string, nextTitle: string): void {
  void chatStore.renameConversation(conversationId, nextTitle)
}

function pinConversation(conversationId: string, pinned: boolean): void {
  void chatStore.pinConversation(conversationId, pinned)
}

function archiveConversation(conversationId: string, archived: boolean): void {
  void chatStore.archiveConversation(conversationId, archived)
}

function removeConversation(conversationId: string): void {
  void chatStore.removeConversation(conversationId)
}

function openAccount(): void {
  accountMenuOpen.value = false
  isAccountOpen.value = true
}

function logout(): void {
  accountMenuOpen.value = false
  auth.logout()
}

onMounted(() => {
  void notebooksStore.fetchNotebooks()
})

watch(
  activeNotebookId,
  (notebookId) => {
    persistActiveNotebook(notebookId)
    if (notebookId) {
      void notebooksStore.fetchNotebook(notebookId)
      void chatStore.loadForNotebook(notebookId)
    }
  },
  { immediate: true },
)

watch(
  () => auth.isLoggedIn,
  (loggedIn) => {
    if (!loggedIn) {
      activeNotebookId.value = null
      persistActiveNotebook(null)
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

      <div class="shell__notebook">
        <button
          type="button"
          class="nb-trigger"
          :aria-expanded="menuOpen"
          aria-label="切换笔记本"
          @click="menuOpen = !menuOpen"
        >
          <span class="nb-trigger__title">{{ activeTitle || '选择笔记本' }}</span>
          <span class="nb-trigger__caret" aria-hidden="true">▾</span>
        </button>

        <template v-if="menuOpen">
          <div class="menu-backdrop" @click="menuOpen = false" />
          <div class="nb-menu" role="menu">
            <p v-if="notebooksStore.isLoading" class="nb-menu__hint">加载中…</p>
            <p v-else-if="!notebooksStore.hasNotebooks" class="nb-menu__hint">还没有笔记本</p>
            <div
              v-for="notebook in notebooksStore.notebooks"
              :key="notebook.notebook_id"
              class="nb-row"
              :class="{ 'nb-row--active': notebook.notebook_id === activeNotebookId }"
            >
              <button type="button" class="nb-row__open" @click="openNotebook(notebook.notebook_id)">
                <span class="nb-row__title">{{ notebook.title }}</span>
                <span class="nb-row__meta">{{ notebook.file_count }} 个文件</span>
              </button>
              <button type="button" class="nb-row__act" @click="startRename(notebook)">改名</button>
              <button type="button" class="nb-row__act" @click="startDelete(notebook)">删除</button>
            </div>
            <button type="button" class="nb-menu__new" @click="startCreate">＋ 新建笔记本</button>
          </div>
        </template>
      </div>

      <div class="shell__right">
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

    <div class="shell__body" :class="{ 'shell__body--empty': !activeNotebookId }">
      <aside v-if="activeNotebookId" class="shell__rail" aria-label="会话">
        <ConversationList
          :conversations="chatStore.conversations"
          :active-conversation-id="chatStore.activeConversationId"
          :loading="chatStore.isLoadingConversations"
          @select="selectConversation"
          @create="newConversation"
          @rename="renameConversation"
          @pin="pinConversation"
          @archive="archiveConversation"
          @remove="removeConversation"
        />
      </aside>

      <main class="shell__main">
        <ChatBox v-if="activeNotebookId" />
        <section v-else class="empty" aria-label="选择笔记本">
          <h1 class="empty__title">把课件和试卷放进来，只回答资料里的问题</h1>
          <p class="empty__hint">先选一个笔记本，或者新建一个。</p>

          <p v-if="notebooksStore.errorMessage" class="empty__error" role="alert">
            {{ notebooksStore.errorMessage }}
          </p>

          <div v-if="notebooksStore.hasNotebooks" class="empty__list">
            <button
              v-for="notebook in notebooksStore.notebooks"
              :key="notebook.notebook_id"
              type="button"
              class="empty__card"
              @click="openNotebook(notebook.notebook_id)"
            >
              <span class="empty__card-title">{{ notebook.title }}</span>
              <span class="empty__card-meta">{{ notebook.file_count }} 个文件</span>
            </button>
          </div>

          <button type="button" class="empty__new" @click="startCreate">＋ 新建笔记本</button>
        </section>
      </main>

      <aside v-if="activeNotebookId" class="shell__side" aria-label="资料">
        <FilePanel :notebook-id="activeNotebookId" />
      </aside>
    </div>
  </div>

  <AccountDialog :open="isAccountOpen" @close="isAccountOpen = false" />

  <TextInputDialog
    :open="createOpen"
    title="新建笔记本"
    label="笔记本名称"
    :maxlength="60"
    @confirm="onCreateConfirm"
    @cancel="createOpen = false"
  />

  <TextInputDialog
    :open="renameTarget !== null"
    title="重命名笔记本"
    label="笔记本名称"
    :initial="renameTarget?.title ?? ''"
    :maxlength="60"
    @confirm="onRenameConfirm"
    @cancel="renameTarget = null"
  />

  <ConfirmDialog
    :open="deleteTarget !== null"
    title="删除笔记本"
    :message="deleteMessage"
    @confirm="onDeleteConfirm"
    @cancel="deleteTarget = null"
  />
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
  padding: 8px 18px;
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

.shell__notebook {
  position: relative;
}

.nb-trigger {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 6px 10px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: var(--color-surface-2);
  font-size: var(--font-size-ui);
}

.nb-trigger:hover {
  border-color: var(--color-accent);
}

.nb-trigger__title {
  max-width: 220px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.nb-trigger__caret {
  color: var(--color-text-muted);
  font-size: 10px;
}

.menu-backdrop {
  position: fixed;
  inset: 0;
  z-index: 20;
}

.nb-menu {
  position: absolute;
  top: calc(100% + 6px);
  left: 0;
  z-index: 30;
  min-width: 320px;
  padding: 6px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background-color: var(--color-surface);
  box-shadow: 0 18px 40px rgba(0, 0, 0, 0.35);
}

.nb-menu__hint {
  margin: 0;
  padding: 8px 10px;
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
}

.nb-row {
  display: flex;
  align-items: center;
  gap: 4px;
  border-radius: var(--radius-sm);
}

.nb-row:hover,
.nb-row--active {
  background-color: var(--color-surface-2);
}

.nb-row__open {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
  padding: 7px 10px;
  text-align: left;
}

.nb-row__title {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.nb-row__meta {
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
}

.nb-row__act {
  flex: none;
  padding: 4px 7px;
  border-radius: var(--radius-sm);
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
}

.nb-row__act:hover {
  color: var(--color-text);
  background-color: var(--color-surface-3);
}

.nb-menu__new {
  width: 100%;
  margin-top: 4px;
  padding: 8px 10px;
  border-top: 1px solid var(--color-border);
  color: var(--color-accent);
  font-size: var(--font-size-ui);
  text-align: left;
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
  grid-template-columns: 280px minmax(0, 1fr) 340px;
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

.shell__side {
  display: flex;
  flex-direction: column;
  min-height: 0;
  overflow: hidden;
  border-left: 1px solid var(--color-border);
  background-color: var(--color-surface);
}

.shell__body--empty {
  display: flex;
}

.shell__body--empty .shell__main {
  flex: 1;
}

.empty {
  display: flex;
  flex: 1;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  padding: 40px 24px;
}

.empty__title {
  margin: 0;
  font-size: 20px;
  font-weight: 600;
  text-align: center;
}

.empty__hint {
  margin: 0 0 10px;
  color: var(--color-text-muted);
  font-size: var(--font-size-body);
}

.empty__error {
  margin: 0;
  color: var(--color-danger);
  font-size: var(--font-size-ui);
}

.empty__list {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 10px;
  max-width: 720px;
}

.empty__card {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 180px;
  padding: 12px 16px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background-color: var(--color-surface);
  text-align: left;
}

.empty__card:hover {
  border-color: var(--color-accent);
}

.empty__card-title {
  font-size: var(--font-size-ui);
}

.empty__card-meta {
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
}

.empty__new {
  margin-top: 8px;
  padding: 8px 16px;
  border: 1px solid var(--color-accent);
  border-radius: var(--radius-sm);
  color: var(--color-accent);
  font-size: var(--font-size-ui);
}

@media (max-width: 1200px) {
  .shell__body {
    grid-template-columns: 260px minmax(0, 1fr);
  }

  .shell__side {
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
