<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import ChatBox from '../components/ChatBox/index.vue'
import NotebookList from '../components/ChatBox/NotebookList.vue'
import ArtifactRail from '../components/ArtifactRail/index.vue'
import FilePanel from '../components/FilePanel/index.vue'
import SourceViewer from '../components/SourceViewer/index.vue'
import AccountDialog from '../components/ui/AccountDialog.vue'
import ModelSettingsDialog from '../components/ui/ModelSettingsDialog.vue'
import { useAuthStore } from '../stores/auth'
import { useNotebooksStore } from '../stores/notebooks'
import { usePreviewStore } from '../stores/preview'
import { themeLabel, useThemeStore } from '../stores/theme'
import { getModelSettings } from '../api/settings'

/** 一个都没有时自动建的本；「新建笔记本」新建空本用另一个名字 */
const DEFAULT_NOTEBOOK_TITLE = '我的笔记本'
const NEW_NOTEBOOK_TITLE = '新的笔记本'

/** 左右两栏的默认宽度与可拖范围（原型里是 264 / 430） */
const DEFAULT_RAIL_WIDTH = 264
const DEFAULT_SIDE_WIDTH = 430
const RAIL_MIN_WIDTH = 200
const RAIL_MAX_WIDTH = 420
const SIDE_MIN_WIDTH = 320
const SIDE_MAX_WIDTH = 680
/** 拖动结束才落盘；键名刻意不叫 notebook_*，别和「当前笔记本」混在一起 */
const RAIL_WIDTH_KEY = 'layout_rail_width'
const SIDE_WIDTH_KEY = 'layout_side_width'
/** 键盘微调一步的像素，拖动仍是连续值 */
const RESIZE_STEP = 16

const auth = useAuthStore()
const notebooksStore = useNotebooksStore()
const previewStore = usePreviewStore()
const themeStore = useThemeStore()

/** 当前打开的笔记本只有 store 里这一份；这里只是只读视图 */
const activeNotebookId = computed<string | null>(() => notebooksStore.currentNotebookId)

const sideCollapsed = ref(false)
const accountMenuOpen = ref(false)
const isAccountOpen = ref(false)
const isModelSettingsOpen = ref(false)
/** 两条链路是否都配齐；没配齐就在顶栏提示一次，别等用户提问才报错 */
const modelSettingsReady = ref(true)
const router = useRouter()
const railWidth = ref(
  readStoredWidth(RAIL_WIDTH_KEY, DEFAULT_RAIL_WIDTH, RAIL_MIN_WIDTH, RAIL_MAX_WIDTH),
)
const sideWidth = ref(
  readStoredWidth(SIDE_WIDTH_KEY, DEFAULT_SIDE_WIDTH, SIDE_MIN_WIDTH, SIDE_MAX_WIDTH),
)
const themeButtonLabel = computed(() => `当前：${themeLabel(themeStore.current)}，点击切换`)
/** 宽度只写 CSS 变量；列轨道仍由 media query 决定，断点逻辑不搬进 JS */
const layoutStyle = computed(() => ({
  '--rail-width': `${railWidth.value}px`,
  '--side-width': `${sideWidth.value}px`,
}))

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

function onToggleTheme(): void {
  themeStore.cycleTheme()
}

function toggleAccountMenu(): void {
  accountMenuOpen.value = !accountMenuOpen.value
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

/**
 * 做题历史是独立的全局页（不属于某个笔记本），
 * 从账户菜单进：它统计的是「这个人」做过什么，不是「这一本」。
 */
function openModelSettings(): void {
  accountMenuOpen.value = false
  isModelSettingsOpen.value = true
}

/** 关掉设置面板后重读一次状态：用户可能刚把 key 补上，提示条要跟着消失。 */
function closeModelSettings(): void {
  isModelSettingsOpen.value = false
  void refreshModelSettings()
}

/** 读一次「模型配了没有」。失败按「已就绪」处理，不让一个提示条挡住整个界面。 */
async function refreshModelSettings(): Promise<void> {
  try {
    const view = await getModelSettings()
    modelSettingsReady.value = view.ready
  } catch {
    modelSettingsReady.value = true
  }
}

function openQuizHistory(): void {
  accountMenuOpen.value = false
  // 单测里挂 AppShell 时不装路由，router 可能是 undefined；导航是增强不是必需
  void router?.push('/user/quiz-history')
}

function logout(): void {
  accountMenuOpen.value = false
  auth.logout()
}

function clampWidth(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, Math.round(value)))
}

/** 刷新后恢复上次拖出来的宽度；存坏了就退回默认，不让布局失真 */
function readStoredWidth(
  key: string,
  fallback: number,
  min: number,
  max: number,
): number {
  if (typeof localStorage === 'undefined') {
    return fallback
  }
  try {
    const stored = Number(localStorage.getItem(key))
    return Number.isFinite(stored) && stored > 0 ? clampWidth(stored, min, max) : fallback
  } catch {
    return fallback
  }
}

/** 只在拖动结束后落盘：拖的过程里每一帧都写 localStorage 没有意义 */
function persistWidth(key: string, value: number): void {
  if (typeof localStorage === 'undefined') {
    return
  }
  try {
    localStorage.setItem(key, String(value))
  } catch {
    // 存储写不进去就只在本次生效，拖动本身不能因此中断
  }
}

interface ResizeSession {
  which: 'rail' | 'side'
  startX: number
  startWidth: number
}

let resizeSession: ResizeSession | null = null

function onResizeMove(event: PointerEvent): void {
  if (!resizeSession) {
    return
  }
  const delta = event.clientX - resizeSession.startX
  if (resizeSession.which === 'rail') {
    railWidth.value = clampWidth(resizeSession.startWidth + delta, RAIL_MIN_WIDTH, RAIL_MAX_WIDTH)
    return
  }
  // 右栏手柄往左拖才是变宽
  sideWidth.value = clampWidth(resizeSession.startWidth - delta, SIDE_MIN_WIDTH, SIDE_MAX_WIDTH)
}

function endResize(): void {
  if (!resizeSession) {
    return
  }
  const { which } = resizeSession
  resizeSession = null
  window.removeEventListener('pointermove', onResizeMove)
  window.removeEventListener('pointerup', endResize)
  window.removeEventListener('pointercancel', endResize)
  if (typeof document !== 'undefined') {
    document.body.classList.remove('is-resizing')
  }
  if (which === 'rail') {
    persistWidth(RAIL_WIDTH_KEY, railWidth.value)
  } else {
    persistWidth(SIDE_WIDTH_KEY, sideWidth.value)
  }
}

function beginResize(which: 'rail' | 'side', event: PointerEvent): void {
  if (event.button !== 0) {
    return
  }
  event.preventDefault()
  resizeSession = {
    which,
    startX: event.clientX,
    startWidth: which === 'rail' ? railWidth.value : sideWidth.value,
  }
  if (typeof document !== 'undefined') {
    document.body.classList.add('is-resizing')
  }
  window.addEventListener('pointermove', onResizeMove)
  window.addEventListener('pointerup', endResize)
  window.addEventListener('pointercancel', endResize)
}

/** 键盘也能调：手柄聚焦后左右键按 16px 一格走 */
function stepWidth(which: 'rail' | 'side', pixels: number): void {
  if (which === 'rail') {
    railWidth.value = clampWidth(railWidth.value + pixels, RAIL_MIN_WIDTH, RAIL_MAX_WIDTH)
    persistWidth(RAIL_WIDTH_KEY, railWidth.value)
    return
  }
  sideWidth.value = clampWidth(sideWidth.value - pixels, SIDE_MIN_WIDTH, SIDE_MAX_WIDTH)
  persistWidth(SIDE_WIDTH_KEY, sideWidth.value)
}

onUnmounted(endResize)

onMounted(async () => {
  void refreshModelSettings()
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
    <div v-if="!modelSettingsReady" class="shell__setup" role="status">
      <span>还没填模型 key，问答和课件检索都用不了。</span>
      <button type="button" class="shell__setup-action" @click="openModelSettings">
        现在去填
      </button>
    </div>
    <header class="shell__top">
      <div class="shell__brand">
        <b>Final Speedrun</b>
        <span>资料优先的学习助手</span>
      </div>

      <div class="shell__right">
        <button
          type="button"
          class="shell__theme"
          :title="themeButtonLabel"
          :aria-label="themeButtonLabel"
          @click="onToggleTheme"
        >
          ◐
        </button>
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
              <button type="button" class="account__item" @click="openModelSettings">模型设置</button>
              <button type="button" class="account__item" @click="openAccount">账号设置</button>
              <button type="button" class="account__item" @click="openQuizHistory">做题历史</button>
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

    <div
      class="shell__body"
      :class="{ 'shell__body--collapsed': sideCollapsed }"
      :style="layoutStyle"
    >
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

      <div
        class="shell__handle shell__handle--rail"
        role="separator"
        aria-orientation="vertical"
        aria-label="调整左栏宽度"
        :aria-valuenow="railWidth"
        :aria-valuemin="RAIL_MIN_WIDTH"
        :aria-valuemax="RAIL_MAX_WIDTH"
        tabindex="0"
        @pointerdown="beginResize('rail', $event)"
        @keydown.left.prevent="stepWidth('rail', -RESIZE_STEP)"
        @keydown.right.prevent="stepWidth('rail', RESIZE_STEP)"
      />

      <main class="shell__main">
        <ChatBox v-if="activeNotebookId" />
      </main>

      <div
        v-if="!sideCollapsed"
        class="shell__handle shell__handle--side"
        role="separator"
        aria-orientation="vertical"
        aria-label="调整右栏宽度"
        :aria-valuenow="sideWidth"
        :aria-valuemin="SIDE_MIN_WIDTH"
        :aria-valuemax="SIDE_MAX_WIDTH"
        tabindex="0"
        @pointerdown="beginResize('side', $event)"
        @keydown.left.prevent="stepWidth('side', -RESIZE_STEP)"
        @keydown.right.prevent="stepWidth('side', RESIZE_STEP)"
      />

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
  <ModelSettingsDialog :open="isModelSettingsOpen" @close="closeModelSettings" />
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

/* 笔记本切换只留左栏一个入口：顶栏不再有第二套下拉 */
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

.shell__setup {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 7px 16px;
  border-bottom: 1px solid var(--color-border);
  background-color: var(--color-accent-soft);
  color: var(--color-text);
  font-size: 12.5px;
}

.shell__setup-action {
  padding: 3px 10px;
  border: 1px solid var(--color-accent);
  border-radius: var(--radius-sm);
  background-color: var(--color-surface);
  color: var(--color-link);
  font-size: 12px;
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

/* 两栏宽度来自 JS 的 CSS 变量；手柄占 0 宽，不改变原型的列宽 */
.shell__body {
  display: grid;
  flex: 1;
  grid-template-columns:
    var(--rail-width, 264px) 0 minmax(0, 1fr)
    0 var(--side-width, 430px);
  min-height: 0;
}

/* 右栏折叠时只剩两列：手柄和右栏都不占轨道 */
.shell__body--collapsed {
  grid-template-columns: var(--rail-width, 264px) 0 minmax(0, 1fr);
}

/* 拖拽手柄：0 宽贴在两栏交界上，命中区靠伪元素向两侧各探 3px */
.shell__handle {
  position: relative;
  z-index: 30;
  width: 0;
  cursor: col-resize;
  outline: none;
  touch-action: none;
}

.shell__handle::after {
  position: absolute;
  top: 0;
  bottom: 0;
  left: -3px;
  width: 6px;
  content: '';
  transition: background-color 0.15s ease;
}

.shell__handle:hover::after,
.shell__handle:focus-visible::after {
  background-color: var(--color-accent-soft);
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

/* 主题切换：顶栏一个 ◐，单击循环三套，不再弹菜单 */
.shell__theme {
  width: 32px;
  height: 32px;
  border-radius: 8px;
  color: var(--color-text-muted);
  font-size: 15px;
}

.shell__theme:hover {
  background-color: var(--color-surface-2);
  color: var(--color-text);
}

.shell__side--collapsed {
  display: none;
}

@media (max-width: 1200px) {
  /* 右栏退成抽屉：只剩左栏 + 手柄 + 对话，右栏手柄隐藏 */
  .shell__body,
  .shell__body--collapsed {
    grid-template-columns: var(--rail-width, 264px) 0 minmax(0, 1fr);
  }

  .shell__handle--side {
    display: none;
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
  /* 左栏也没了：只剩对话，两只手柄都隐藏 */
  .shell__body,
  .shell__body--collapsed {
    grid-template-columns: minmax(0, 1fr);
  }

  .shell__rail,
  .shell__handle--rail {
    display: none;
  }
}
</style>
