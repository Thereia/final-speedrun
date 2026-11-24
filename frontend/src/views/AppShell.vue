<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import ChatBox from '../components/ChatBox/index.vue'
import ConversationList from '../components/ChatBox/ConversationList.vue'
import FilePanel from '../components/FilePanel/index.vue'
import SourceViewer from '../components/SourceViewer/index.vue'
import AccountDialog from '../components/ui/AccountDialog.vue'
import ConfirmDialog from '../components/ui/ConfirmDialog.vue'
import TextInputDialog from '../components/ui/TextInputDialog.vue'
import { useAuthStore } from '../stores/auth'
import { useChatStore } from '../stores/chat'
import { useNotebooksStore } from '../stores/notebooks'
import { usePreviewStore } from '../stores/preview'
import type { NotebookSummary } from '../api/notebooks'

/** 当前打开的笔记本：刷新页面后回到同一本，而不是回到空壳 */
const ACTIVE_NOTEBOOK_KEY = 'notebook_active_id'
const DEFAULT_NOTEBOOK_TITLE = '我的笔记本'

const auth = useAuthStore()
const notebooksStore = useNotebooksStore()
const chatStore = useChatStore()
const previewStore = usePreviewStore()

const activeNotebookId = ref<string | null>(
  typeof localStorage === 'undefined' ? null : localStorage.getItem(ACTIVE_NOTEBOOK_KEY),
)

const menuOpen = ref(false)
const sideCollapsed = ref(false)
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

const notebookNotice = computed(() => {
  if (activeNotebookId.value || notebooksStore.isLoading) {
    return ''
  }
  return notebooksStore.errorMessage ?? '还没有可用的笔记本'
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

onMounted(async () => {
  await notebooksStore.fetchNotebooks()
  const known = notebooksStore.notebooks.map((notebook) => notebook.notebook_id)
  // 本地记住的笔记本已被删掉时，别停在一个不存在的会话里
  if (activeNotebookId.value && !known.includes(activeNotebookId.value)) {
    activeNotebookId.value = null
  }
  if (activeNotebookId.value) {
    return
  }
  if (notebooksStore.notebooks.length > 0) {
    // 没有记录「上次打开的笔记本」时，直接进第一个：不留入口页
    openNotebook(notebooksStore.notebooks[0].notebook_id)
    return
  }
  // 一个都没有：直接在问答页里建一个默认本，用户不用先过一道「新建」流程
  const created = await notebooksStore.createNotebook(DEFAULT_NOTEBOOK_TITLE)
  if (created) {
    openNotebook(created.notebook_id)
  }
})

watch(
  activeNotebookId,
  (notebookId) => {
    persistActiveNotebook(notebookId)
    previewStore.close()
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
      <button type="button" class="shell__notice-action" @click="startCreate">新建笔记本</button>
    </p>

    <div class="shell__body">
      <aside v-if="activeNotebookId" class="shell__rail" aria-label="会话与产物">
        <div class="shell__conversations">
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
        </div>

        <div class="shell__rail-sep" />

        <div class="shell__rail-head">
          <h2>产物</h2>
          <span class="shell__rail-soon">占位</span>
        </div>
        <ul class="shell__artifacts">
          <li class="shell__artifact shell__artifact--disabled" title="产物管线未实现，这里是占位">
            <span class="shell__artifact-icon">题</span>
            <span class="shell__artifact-body">
              <span class="shell__artifact-title">实验三自测 · 题目集</span>
              <span class="shell__artifact-meta">10 题 · 占位</span>
            </span>
          </li>
          <li class="shell__artifact shell__artifact--disabled" title="产物管线未实现，这里是占位">
            <span class="shell__artifact-icon">题</span>
            <span class="shell__artifact-body">
              <span class="shell__artifact-title">期末模拟 · 题目集</span>
              <span class="shell__artifact-meta">12 题 · 占位</span>
            </span>
          </li>
          <li class="shell__artifact shell__artifact--disabled" title="产物管线未实现，这里是占位">
            <span class="shell__artifact-icon shell__artifact-icon--warm">视</span>
            <span class="shell__artifact-body">
              <span class="shell__artifact-title">2PL 讲解 · 视频脚本</span>
              <span class="shell__artifact-meta">3 分 40 秒 · 占位</span>
            </span>
          </li>
        </ul>
      </aside>

      <main class="shell__main">
        <div v-if="activeNotebookId" class="shell__tabs">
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
        <ChatBox v-if="activeNotebookId" />
      </main>

      <aside
        v-if="activeNotebookId"
        class="shell__side"
        :class="{ 'shell__side--preview': previewStore.isOpen, 'shell__side--collapsed': sideCollapsed }"
        aria-label="资料与原文"
      >
        <FilePanel :notebook-id="activeNotebookId" />
        <SourceViewer v-if="previewStore.isOpen" />
        <section v-else class="shell__viewer-empty" aria-label="原文">
          <header class="shell__viewer-head">
            <span class="shell__viewer-title">原文</span>
            <span class="shell__viewer-hint">点正文角标查看</span>
          </header>
          <div class="shell__paper-wrap">
            <div class="shell__paper">
              <p class="shell__paper-ph">原文预览</p>
              <h3 class="shell__paper-title">还没有打开原文</h3>
              <p>点击回答里的 <span class="shell__paper-cite">[1]</span> 角标，这里会翻到对应的那一页。</p>
              <p>试卷 / 作业同样可以打开；DOCX 会提示只支持在新标签查看。</p>
            </div>
          </div>
        </section>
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

.shell__side :deep(.file-panel) {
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



.shell__viewer-empty {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-height: 0;
  border-top: 1px solid var(--color-border);
}

.shell__viewer-head {
  display: flex;
  flex: none;
  align-items: center;
  gap: 8px;
  padding: 8px 14px;
  border-bottom: 1px solid var(--color-border);
}

.shell__viewer-title {
  color: var(--color-text-muted);
  font-size: 11.5px;
  font-weight: 600;
  letter-spacing: 0.09em;
  text-transform: uppercase;
}

.shell__viewer-hint {
  margin-left: auto;
  color: var(--color-text-muted);
  font-size: 11px;
}

.shell__paper-wrap {
  flex: 1;
  min-height: 0;
  padding: 14px;
  overflow: auto;
  background-color: var(--color-surface-2);
}

.shell__paper {
  min-height: 100%;
  padding: 28px;
  border: 1px solid var(--color-border);
  border-radius: 4px;
  background-color: #fffdf8;
  box-shadow: 0 12px 30px rgba(20, 24, 30, 0.07);
  color: #22262e;
  font-family: 'Songti SC', 'SimSun', Georgia, serif;
  font-size: 12.5px;
  line-height: 2;
}

.shell__paper-ph {
  margin: 0 0 16px;
  color: #9aa0a8;
  font-family: var(--font, inherit);
  font-size: 10.5px;
  letter-spacing: 0.12em;
}

.shell__paper-title {
  margin: 0 0 11px;
  font-size: 15px;
  font-family: system-ui, 'Microsoft YaHei', sans-serif;
}

.shell__paper p {
  margin: 0 0 9px;
  text-align: justify;
}

.shell__paper-cite {
  color: #2f6690;
}

/* ── 原型版式：左栏会话 + 产物占位、标签条、右栏宽度 ── */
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

.shell__conversations {
  display: flex;
  flex: 0 1 auto;
  max-height: 44%;
  min-height: 0;
  overflow: hidden;
}

.shell__conversations :deep(.conversation-list) {
  flex: 1;
  min-height: 0;
}

.shell__conversations :deep(.conversation-list__header) {
  padding: 13px 14px 7px;
}

.shell__conversations :deep(.conversation-list__title) {
  color: var(--color-text-muted);
  font-size: 11.5px;
  font-weight: 600;
  letter-spacing: 0.09em;
  text-transform: uppercase;
}

.shell__conversations :deep(.conversation-list__create) {
  padding: 5px 9px;
  border-color: var(--color-accent-soft);
  border-radius: 8px;
  background-color: var(--color-accent-soft);
  color: var(--color-link);
  font-size: 12.5px;
}

.shell__conversations :deep(.conversation-list__items) {
  padding: 0 8px 4px;
}

.shell__conversations :deep(.conversation-list__item) {
  padding: 8px 10px 8px 12px;
  border-radius: 8px;
}

.shell__conversations :deep(.conversation-list__item-title) {
  font-size: 13px;
}

.shell__conversations :deep(.conversation-list__item-meta) {
  font-size: 11.5px;
}

.shell__rail-sep {
  height: 1px;
  margin: 6px 10px;
  background-color: var(--color-border);
}

.shell__rail-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 6px 14px 4px;
}

.shell__rail-head h2 {
  margin: 0;
  color: var(--color-text-muted);
  font-size: 11.5px;
  font-weight: 600;
  letter-spacing: 0.09em;
  text-transform: uppercase;
}

.shell__rail-soon {
  padding: 0 5px;
  border: 1px solid var(--color-border);
  border-radius: 4px;
  color: var(--color-text-muted);
  font-size: 10px;
}

.shell__artifacts {
  flex: 1 1 auto;
  min-height: 0;
  margin: 0;
  padding: 0 8px 8px;
  overflow: auto;
  list-style: none;
}

.shell__artifact {
  display: flex;
  gap: 9px;
  padding: 8px 10px;
  border-radius: 8px;
}

.shell__artifact--disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.shell__artifact-icon {
  display: grid;
  flex: none;
  width: 24px;
  height: 24px;
  margin-top: 1px;
  place-items: center;
  border-radius: 6px;
  background-color: var(--color-accent-soft);
  color: var(--color-link);
  font-size: 11px;
  font-weight: 700;
}

.shell__artifact-icon--warm {
  background-color: rgba(154, 107, 31, 0.1);
  color: #9a6b1f;
}

.shell__artifact-body {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.shell__artifact-title {
  overflow: hidden;
  color: var(--color-text);
  font-size: 12.5px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.shell__artifact-meta {
  color: var(--color-text-muted);
  font-size: 11px;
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
