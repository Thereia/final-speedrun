<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import ChatBox from '../components/ChatBox/index.vue'
import NotebookList from '../components/ChatBox/NotebookList.vue'
import ArtifactRail from '../components/ArtifactRail/index.vue'
import FilePanel from '../components/FilePanel/index.vue'
import SourceViewer from '../components/SourceViewer/index.vue'
import AccountDialog from '../components/ui/AccountDialog.vue'
import { useAuthStore } from '../stores/auth'
import { useNotebooksStore } from '../stores/notebooks'
import { usePreviewStore } from '../stores/preview'
import { THEMES, useThemeStore } from '../stores/theme'
import type { ThemeId } from '../stores/theme'

/** 一个都没有时自动建的本；「新建笔记本」新建空本用另一个名字 */
const DEFAULT_NOTEBOOK_TITLE = '我的笔记本'
const NEW_NOTEBOOK_TITLE = '新的笔记本'

const auth = useAuthStore()
const notebooksStore = useNotebooksStore()
const previewStore = usePreviewStore()
const themeStore = useThemeStore()

/** 当前打开的笔记本只有 store 里这一份；这里只是只读视图 */
const activeNotebookId = computed<string | null>(() => notebooksStore.currentNotebookId)

const sideCollapsed = ref(false)
const accountMenuOpen = ref(false)
const isAccountOpen = ref(false)
const themeMenuOpen = ref(false)
const notebookMenuOpen = ref(false)

/** 顶栏切换器的标题：优先用详情，详情还没回来就用列表里这一条 */
const currentNotebookTitle = computed<string>(() => {
  const detailTitle = notebooksStore.currentNotebook?.title?.trim()
  if (detailTitle) {
    return detailTitle
  }
  const summary = notebooksStore.notebooks.find(
    (notebook) => notebook.notebook_id === activeNotebookId.value,
  )
  return summary?.title?.trim() || '未命名笔记本'
})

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

/** 「新建笔记本」= 新建一个空笔记本，创建后直接进入 */
async function createNotebook(): Promise<void> {
  const created = await notebooksStore.createNotebook(NEW_NOTEBOOK_TITLE)
  if (created) {
    await notebooksStore.openNotebook(created.notebook_id)
  }
}

function chooseTheme(id: ThemeId): void {
  themeStore.setTheme(id)
  themeMenuOpen.value = false
}

/** 顶栏三个菜单同一时刻只开一个，点另一个先把前一个收起来 */
function toggleThemeMenu(): void {
  themeMenuOpen.value = !themeMenuOpen.value
  notebookMenuOpen.value = false
  accountMenuOpen.value = false
}

function toggleAccountMenu(): void {
  accountMenuOpen.value = !accountMenuOpen.value
  notebookMenuOpen.value = false
  themeMenuOpen.value = false
}

/** 顶栏切换器：只控制下拉开合，当前笔记本仍然只有 store 里那一个 id */
function toggleNotebookMenu(): void {
  if (notebooksStore.notebooks.length === 0) {
    return
  }
  themeMenuOpen.value = false
  accountMenuOpen.value = false
  notebookMenuOpen.value = !notebookMenuOpen.value
}

/** 与点左栏同一条路径：openNotebook 负责切当前 + 拉详情 + 拉消息 */
function switchNotebook(notebookId: string): void {
  notebookMenuOpen.value = false
  if (notebookId === activeNotebookId.value) {
    return
  }
  openNotebook(notebookId)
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

      <div class="notebook-picker">
        <button
          type="button"
          class="notebook-picker__trigger"
          title="切换笔记本"
          aria-haspopup="menu"
          :aria-expanded="notebookMenuOpen"
          :disabled="notebooksStore.notebooks.length === 0"
          @click="toggleNotebookMenu"
        >
          <span class="notebook-picker__name">{{ currentNotebookTitle }}</span>
          <span class="notebook-picker__caret" aria-hidden="true">▼</span>
        </button>
        <template v-if="notebookMenuOpen">
          <div class="menu-backdrop" @click="notebookMenuOpen = false" />
          <div class="notebook-picker__menu" role="menu" aria-label="笔记本">
            <p class="notebook-picker__heading">笔记本（资料范围）</p>
            <button
              v-for="notebook in notebooksStore.notebooks"
              :key="notebook.notebook_id"
              type="button"
              role="menuitemradio"
              :aria-checked="notebook.notebook_id === activeNotebookId"
              class="notebook-picker__item"
              @click="switchNotebook(notebook.notebook_id)"
            >
              <span class="notebook-picker__item-name">{{
                notebook.title?.trim() || '未命名笔记本'
              }}</span>
              <small class="notebook-picker__item-meta">
                {{ notebook.file_count }} 个文件
                <template v-if="notebook.is_archived"> · 已归档</template>
                <template v-if="notebook.notebook_id === activeNotebookId"> · 当前</template>
              </small>
            </button>
          </div>
        </template>
      </div>

      <div class="shell__right">
        <div class="theme">
          <button
            type="button"
            class="shell__theme"
            title="切换主题（冷白 / 墨夜 / 纸墨）"
            aria-label="切换主题"
            :aria-expanded="themeMenuOpen"
            @click="toggleThemeMenu"
          >
            ◐
          </button>
          <template v-if="themeMenuOpen">
            <div class="menu-backdrop" @click="themeMenuOpen = false" />
            <div class="theme__menu" role="menu" aria-label="界面主题">
              <button
                v-for="option in THEMES"
                :key="option.id"
                type="button"
                role="menuitemradio"
                :aria-checked="themeStore.current === option.id"
                class="theme__item"
                :class="{ 'theme__item--active': themeStore.current === option.id }"
                @click="chooseTheme(option.id)"
              >
                {{ option.label }}
              </button>
            </div>
          </template>
        </div>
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
            @click="toggleAccountMenu"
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
      <button type="button" class="shell__notice-action" @click="createNotebook">新建笔记本</button>
    </p>

    <div class="shell__body">
      <aside class="shell__rail" aria-label="笔记本与产物">
        <div class="shell__rail-notebooks">
          <NotebookList
            :notebooks="notebooksStore.notebooks"
            :active-notebook-id="activeNotebookId"
            :loading="notebooksStore.isLoadingList"
            @select="openNotebook"
            @create="createNotebook"
            @rename="renameNotebook"
            @pin="pinNotebook"
            @archive="archiveNotebook"
            @remove="removeNotebook"
          />
        </div>
        <div class="shell__rail-sep" aria-hidden="true" />
        <ArtifactRail />
      </aside>

      <main class="shell__main">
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

/* 顶栏笔记本切换器：显示当前本，点开列全部；切换只走 store 的 openNotebook */
.notebook-picker {
  position: relative;
}

.notebook-picker__trigger {
  display: flex;
  align-items: center;
  gap: 8px;
  max-width: 280px;
  padding: 6px 10px;
  border: 1px solid var(--color-border);
  border-radius: 8px;
  background-color: var(--color-surface-2);
  color: var(--color-text);
  font-size: 13px;
}

.notebook-picker__trigger:hover:not(:disabled) {
  border-color: var(--color-accent);
}

.notebook-picker__trigger:disabled {
  cursor: default;
  opacity: 0.55;
}

.notebook-picker__name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.notebook-picker__caret {
  flex: none;
  color: var(--color-text-faint);
  font-size: 10px;
}

.notebook-picker__menu {
  position: absolute;
  top: calc(100% + 6px);
  left: 0;
  z-index: 60;
  min-width: 280px;
  padding: 6px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background-color: var(--color-surface);
  box-shadow: var(--shadow-pop);
}

.notebook-picker__heading {
  margin: 0;
  padding: 4px 9px 6px;
  color: var(--color-text-faint);
  font-size: 11px;
}

.notebook-picker__item {
  display: block;
  width: 100%;
  padding: 7px 9px;
  border: 0;
  border-radius: 7px;
  background: none;
  text-align: left;
}

.notebook-picker__item:hover {
  background-color: var(--color-surface-2);
}

.notebook-picker__item-name {
  display: block;
  overflow: hidden;
  color: var(--color-text);
  font-size: 13px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.notebook-picker__item-meta {
  display: block;
  color: var(--color-text-faint);
  font-size: 11.5px;
}

.notebook-picker__item[aria-checked='true'] .notebook-picker__item-name {
  color: var(--color-link);
  font-weight: 600;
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
  box-shadow: var(--shadow-pop);
}

.account__item {
  display: block;
  width: 100%;
  padding: 7px 10px;
  border: 0;
  border-radius: var(--radius-sm);
  background: none;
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

/* 笔记本列表最多占半栏，剩下的留给产物区；条目多时列表自己滚 */
.shell__rail-notebooks {
  display: flex;
  flex: 0 1 auto;
  min-height: 0;
  max-height: 52%;
  overflow: hidden;
}

.shell__rail-sep {
  flex: none;
  height: 1px;
  margin: 6px 10px;
  background-color: var(--color-border);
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

/* 主题切换：顶栏一个 ◐，点开是三选一 */
.shell__theme {
  width: 32px;
  height: 32px;
  border-radius: 8px;
  color: var(--color-text-muted);
  font-size: 15px;
}

.shell__theme:hover,
.shell__theme[aria-expanded='true'] {
  background-color: var(--color-surface-2);
  color: var(--color-text);
}

.theme {
  position: relative;
}

.theme__menu {
  position: absolute;
  top: calc(100% + 8px);
  right: 0;
  z-index: 30;
  min-width: 132px;
  padding: 6px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background-color: var(--color-surface);
  box-shadow: var(--shadow-pop);
}

.theme__item {
  display: block;
  width: 100%;
  padding: 7px 10px;
  border: 0;
  border-radius: var(--radius-sm);
  background: none;
  color: var(--color-text);
  font-size: var(--font-size-ui);
  text-align: left;
}

.theme__item:hover {
  background-color: var(--color-surface-2);
}

.theme__item--active {
  color: var(--color-link);
  font-weight: 600;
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
    box-shadow: var(--shadow-overlay);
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
