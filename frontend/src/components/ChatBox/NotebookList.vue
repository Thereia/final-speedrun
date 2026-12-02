<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'
import type { NotebookSummary } from '../../api/notebooks'

/**
 * 左栏笔记本列表。
 *
 * 一本笔记本就是一段对话：数据来自 notebooks store，一行显示标题、文件数、
 * 消息数、时间与置顶标记；行内菜单做重命名 / 置顶 / 归档 / 删除（删除要二次
 * 确认）。「新建笔记本」由上层新建一个空本并直接进入。
 */
const props = defineProps<{
  notebooks: NotebookSummary[]
  activeNotebookId: string | null
  loading: boolean
}>()

const emit = defineEmits<{
  select: [notebookId: string]
  create: []
  rename: [notebookId: string, title: string]
  pin: [notebookId: string, pinned: boolean]
  archive: [notebookId: string, archived: boolean]
  remove: [notebookId: string]
}>()

/** 行内展开的三种状态：菜单 / 重命名 / 删除确认 */
type RowMode = 'menu' | 'rename' | 'confirm'

const rowMode = ref<{ id: string; mode: RowMode } | null>(null)
const draftTitle = ref('')
const renameInputRef = ref<HTMLInputElement[]>([])
const confirmCancelRef = ref<HTMLButtonElement[]>([])

/** 已归档分组默认折叠：归档是低频操作，不喧宾夺主 */
const archivedOpen = ref(false)

/** 列表条目：普通笔记本行，或列表底部的「已归档（N）」分组标题 */
type ListEntry =
  | { kind: 'notebook'; notebook: NotebookSummary }
  | { kind: 'archived-header'; count: number }

const archivedNotebooks = computed<NotebookSummary[]>(() =>
  props.notebooks.filter((notebook) => notebook.is_archived),
)

/**
 * 把两组笔记本摊平成一个列表：未归档照旧在前，归档分组标题在底部。
 * 行内状态机（rowMode）按笔记本 id 判断，两组共用同一套重命名 / 确认逻辑。
 */
const entries = computed<ListEntry[]>(() => {
  const list: ListEntry[] = props.notebooks
    .filter((notebook) => !notebook.is_archived)
    .map((notebook) => ({ kind: 'notebook' as const, notebook }))
  if (archivedNotebooks.value.length === 0) {
    return list
  }
  list.push({ kind: 'archived-header', count: archivedNotebooks.value.length })
  if (archivedOpen.value) {
    for (const notebook of archivedNotebooks.value) {
      list.push({ kind: 'notebook', notebook })
    }
  }
  return list
})

function entryKey(entry: ListEntry): string {
  return entry.kind === 'notebook'
    ? entry.notebook.notebook_id
    : 'notebook-list-archived'
}

/** 标题为空（老数据 / 新建本还没起名）时给个可读兜底 */
function titleOf(notebook: NotebookSummary): string {
  const title = notebook.title?.trim()
  return title && title.length > 0 ? title : '未命名笔记本'
}

/** 列表只显示到分钟，而不是完整 ISO 串 */
function formatTime(iso: string | null | undefined): string {
  if (!iso) {
    return ''
  }
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) {
    return ''
  }
  const pad = (value: number): string => String(value).padStart(2, '0')
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(
    date.getMinutes(),
  )}`
}

/** 最后一次活动时间：没聊过就用更新 / 创建时间兜底 */
function timeOf(notebook: NotebookSummary): string {
  return formatTime(notebook.last_message_at ?? notebook.updated_at ?? notebook.created_at)
}

function isRow(notebook: NotebookSummary, mode: RowMode): boolean {
  // 显式判 null 而不是 `?.id === notebook_id`：两边都可能是 undefined，
  // `undefined === undefined` 为真，接着读 rowMode.value.mode 就是空指针（整页白屏）。
  return (
    rowMode.value !== null &&
    rowMode.value.id === notebook.notebook_id &&
    rowMode.value.mode === mode
  )
}

function closeRow(): void {
  rowMode.value = null
  draftTitle.value = ''
}

function onSelect(notebook: NotebookSummary): void {
  closeRow()
  emit('select', notebook.notebook_id)
}

function toggleMenu(notebook: NotebookSummary): void {
  if (isRow(notebook, 'menu')) {
    closeRow()
    return
  }
  rowMode.value = { id: notebook.notebook_id, mode: 'menu' }
  draftTitle.value = ''
}

function togglePin(notebook: NotebookSummary): void {
  closeRow()
  emit('pin', notebook.notebook_id, !notebook.is_pinned)
}

/** 分组标题只负责折叠 / 展开；收起时顺手关掉行内菜单，别让焦点留在看不见的行上 */
function toggleArchived(): void {
  closeRow()
  archivedOpen.value = !archivedOpen.value
}

/** 归档 / 取消归档：行会换到另一组，当前打开的笔记本不跟着切 */
function toggleArchive(notebook: NotebookSummary): void {
  closeRow()
  emit('archive', notebook.notebook_id, !notebook.is_archived)
}

async function startRename(notebook: NotebookSummary): Promise<void> {
  draftTitle.value = titleOf(notebook)
  rowMode.value = { id: notebook.notebook_id, mode: 'rename' }
  await nextTick()
  renameInputRef.value?.[0]?.focus()
  renameInputRef.value?.[0]?.select()
}

/**
 * 改名提交口径：Enter 提交、Esc 取消、失焦提交。
 * 失焦提交前会先把编辑态收起来，避免「Esc 之后又触发一次 blur 提交」。
 */
function commitRename(notebook: NotebookSummary): void {
  if (!isRow(notebook, 'rename')) {
    return
  }
  const next = draftTitle.value.trim()
  const current = (notebook.title ?? '').trim()
  closeRow()
  if (next.length === 0 || next === current) {
    // 空标题后端会 422，这里直接当取消；没改也不用发请求
    return
  }
  emit('rename', notebook.notebook_id, next)
}

function cancelRename(): void {
  closeRow()
}

async function askDelete(notebook: NotebookSummary): Promise<void> {
  rowMode.value = { id: notebook.notebook_id, mode: 'confirm' }
  draftTitle.value = ''
  await nextTick()
  // 把焦点放到「取消」上：删错了只需要一次回车/空格就能退出来
  confirmCancelRef.value?.[0]?.focus()
}

function cancelDelete(): void {
  closeRow()
}

function confirmDelete(notebook: NotebookSummary): void {
  closeRow()
  emit('remove', notebook.notebook_id)
}

/**
 * 点空白处收起菜单 / 取消删除确认。
 * 重命名不在这里关：它依赖 blur 提交，提前关掉会把用户刚输入的内容吞掉。
 */
function onDocumentPointerDown(event: PointerEvent): void {
  const active = rowMode.value
  if (!active || active.mode === 'rename') {
    return
  }
  const target = event.target as HTMLElement | null
  if (target?.closest('.notebook-list__row')) {
    return
  }
  closeRow()
}

onMounted(() => {
  document.addEventListener('pointerdown', onDocumentPointerDown, true)
})

onUnmounted(() => {
  document.removeEventListener('pointerdown', onDocumentPointerDown, true)
})
</script>

<template>
  <section class="notebook-list" aria-label="笔记本列表">
    <header class="notebook-list__header">
      <h2 class="notebook-list__title">笔记本</h2>
      <button type="button" class="notebook-list__create" @click="emit('create')">
        新建笔记本
      </button>
    </header>

    <p v-if="props.loading && props.notebooks.length === 0" class="notebook-list__status">
      加载中…
    </p>

    <p v-else-if="props.notebooks.length === 0" class="notebook-list__status">
      还没有笔记本，点「新建笔记本」开始。
    </p>

    <ul v-else class="notebook-list__items">
      <li
        v-for="entry in entries"
        :key="entryKey(entry)"
        class="notebook-list__row"
        :class="{ 'notebook-list__row--group': entry.kind === 'archived-header' }"
        @keydown.esc.stop="closeRow"
      >
        <!-- 已归档分组标题：默认折叠，点整行展开 / 收起 -->
        <button
          v-if="entry.kind === 'archived-header'"
          type="button"
          class="notebook-list__group-toggle"
          :aria-expanded="archivedOpen"
          @click="toggleArchived"
        >
          <span class="notebook-list__group-title">已归档（{{ entry.count }}）</span>
          <span class="notebook-list__group-caret" aria-hidden="true">{{
            archivedOpen ? '▾' : '▸'
          }}</span>
        </button>

        <template v-else>
          <!-- 重命名：行内 input，Enter 提交 / Esc 取消 / 失焦提交 -->
          <div v-if="isRow(entry.notebook, 'rename')" class="notebook-list__rename-row">
            <input
              ref="renameInputRef"
              v-model="draftTitle"
              class="notebook-list__rename"
              maxlength="60"
              aria-label="笔记本标题"
              @keydown.enter.prevent="commitRename(entry.notebook)"
              @keydown.esc.prevent.stop="cancelRename"
              @blur="commitRename(entry.notebook)"
            />
          </div>

          <!-- 删除确认：自绘，不用系统 confirm -->
          <div
            v-else-if="isRow(entry.notebook, 'confirm')"
            class="notebook-list__confirm"
            role="group"
            aria-label="确认删除笔记本"
          >
            <span class="notebook-list__confirm-text">确认删除？</span>
            <button
              ref="confirmCancelRef"
              type="button"
              class="notebook-list__confirm-cancel"
              @click="cancelDelete"
            >
              取消
            </button>
            <button
              type="button"
              class="notebook-list__confirm-delete"
              @click="confirmDelete(entry.notebook)"
            >
              删除
            </button>
          </div>

          <template v-else>
            <!-- 触发器相对「这一行标题」定位：菜单展开后行变高，⋯ 不能跟着跑到菜单那一行 -->
            <div class="notebook-list__head">
              <button
                type="button"
                class="notebook-list__item"
                :class="{
                  'notebook-list__item--active':
                    entry.notebook.notebook_id === props.activeNotebookId,
                }"
                :aria-current="
                  entry.notebook.notebook_id === props.activeNotebookId ? 'true' : undefined
                "
                @click="onSelect(entry.notebook)"
              >
                <span class="notebook-list__item-title">{{ titleOf(entry.notebook) }}</span>
                <span class="notebook-list__item-meta">
                  <!-- 归档组不显示置顶标记：置顶是「工作集」里的排序手段，归档后没有意义 -->
                  <span
                    v-if="entry.notebook.is_pinned && !entry.notebook.is_archived"
                    class="notebook-list__pin"
                    >已置顶</span
                  >
                  {{ entry.notebook.file_count }} 个文件 · {{ entry.notebook.message_count }} 条
                  <template v-if="timeOf(entry.notebook)">
                    · {{ timeOf(entry.notebook) }}
                  </template>
                </span>
              </button>

              <button
                type="button"
                class="notebook-list__trigger"
                :class="{
                  'notebook-list__trigger--open': isRow(entry.notebook, 'menu'),
                }"
                aria-haspopup="menu"
                :aria-expanded="isRow(entry.notebook, 'menu')"
                :aria-label="`笔记本操作：${titleOf(entry.notebook)}`"
                @click="toggleMenu(entry.notebook)"
              >
                ⋯
              </button>
            </div>

            <!-- 菜单就地展开，不做浮层：侧栏可滚动，浮层容易被裁掉一半 -->
            <div
              v-if="isRow(entry.notebook, 'menu')"
              class="notebook-list__actions"
              role="menu"
            >
              <!-- 已归档行只保留「取消归档 / 删除」：重命名与置顶在归档分组里没有意义 -->
              <template v-if="!entry.notebook.is_archived">
                <button
                  type="button"
                  role="menuitem"
                  class="notebook-list__action"
                  @click="startRename(entry.notebook)"
                >
                  重命名
                </button>
                <button
                  type="button"
                  role="menuitem"
                  class="notebook-list__action"
                  @click="togglePin(entry.notebook)"
                >
                  {{ entry.notebook.is_pinned ? '取消置顶' : '置顶' }}
                </button>
                <button
                  type="button"
                  role="menuitem"
                  class="notebook-list__action"
                  @click="toggleArchive(entry.notebook)"
                >
                  归档
                </button>
              </template>
              <template v-else>
                <button
                  type="button"
                  role="menuitem"
                  class="notebook-list__action"
                  @click="toggleArchive(entry.notebook)"
                >
                  取消归档
                </button>
              </template>
              <button
                type="button"
                role="menuitem"
                class="notebook-list__action notebook-list__action--danger"
                @click="askDelete(entry.notebook)"
              >
                删除
              </button>
            </div>
          </template>
        </template>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.notebook-list {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  min-height: 0;
}

.notebook-list__header {
  display: flex;
  flex: none;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 13px 14px 7px;
}

.notebook-list__title {
  margin: 0;
  color: var(--color-text-muted);
  font-size: 11.5px;
  font-weight: 600;
  letter-spacing: 0.09em;
  text-transform: uppercase;
}

.notebook-list__create {
  padding: 5px 9px;
  border: 1px solid var(--color-accent-soft);
  border-radius: 8px;
  background-color: var(--color-accent-soft);
  color: var(--color-link);
  font-size: 12.5px;
}

.notebook-list__create:hover {
  border-color: var(--color-accent);
  color: var(--color-accent);
}

.notebook-list__status {
  margin: 0;
  padding: 12px 14px;
  color: var(--color-text-muted);
  font-size: var(--font-size-ui);
  line-height: 1.6;
}

.notebook-list__items {
  flex: 1;
  margin: 0;
  padding: 0 8px 4px;
  overflow-y: auto;
  list-style: none;
}

.notebook-list__row {
  position: relative;
}

/* 已归档分组：用一条分隔线与上面的未归档笔记本分开 */
.notebook-list__row--group {
  margin-top: 4px;
  border-top: 1px solid var(--color-border);
}

.notebook-list__group-toggle {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
  padding: 8px 6px;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
  text-align: left;
}

.notebook-list__group-toggle:hover {
  background-color: var(--color-surface-3);
  color: var(--color-text);
}

.notebook-list__group-title {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.notebook-list__group-caret {
  flex: none;
  font-size: 10px;
}

/* 标题 + 触发器是一个定位整体；菜单展开只加在这之下 */
.notebook-list__head {
  position: relative;
}

.notebook-list__item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  width: 100%;
  /* 右侧给「⋯」让位，标题不会被按钮压住 */
  padding: 8px 40px 8px 12px;
  border: none;
  border-radius: 8px;
  background: transparent;
  text-align: left;
}

.notebook-list__item:hover {
  background-color: var(--color-surface-3);
}

.notebook-list__item--active {
  background-color: var(--color-accent-soft);
  box-shadow: inset 2px 0 0 var(--color-accent);
}

.notebook-list__item-title {
  overflow: hidden;
  color: var(--color-text);
  font-size: 13px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.notebook-list__item--active .notebook-list__item-title {
  color: var(--color-accent);
}

.notebook-list__item-meta {
  overflow: hidden;
  color: var(--color-text-muted);
  font-size: 11.5px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.notebook-list__pin {
  margin-right: 4px;
  color: var(--color-accent);
}

.notebook-list__trigger {
  position: absolute;
  top: 50%;
  right: 4px;
  display: flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  padding: 0;
  transform: translateY(-50%);
  border: none;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--color-text-muted);
  font-size: 14px;
  line-height: 1;
}

.notebook-list__trigger:hover,
.notebook-list__trigger--open {
  background-color: var(--color-surface-3);
  color: var(--color-text);
}

/* 菜单就地展开：不覆盖内容、不会被侧栏的滚动容器裁掉 */
.notebook-list__actions {
  display: flex;
  gap: 6px;
  padding: 0 12px 8px;
}

.notebook-list__action {
  flex: 1;
  padding: 3px 8px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background: var(--color-surface-2);
  color: var(--color-text);
  font-size: var(--font-size-aux);
}

.notebook-list__action:hover {
  border-color: var(--color-accent);
  color: var(--color-accent);
}

.notebook-list__action--danger {
  color: var(--color-danger);
}

.notebook-list__action--danger:hover {
  border-color: var(--color-danger-border);
  color: var(--color-danger);
}

.notebook-list__rename-row {
  padding: 6px 12px;
}

.notebook-list__rename {
  width: 100%;
  padding: 5px 8px;
  border: 1px solid var(--color-accent);
  border-radius: var(--radius-sm);
  background-color: var(--color-bg);
  color: var(--color-text);
  font-size: var(--font-size-ui);
  outline: none;
}

.notebook-list__confirm {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 12px;
}

.notebook-list__confirm-text {
  flex: 1;
  color: var(--color-danger);
  font-size: var(--font-size-ui);
}

.notebook-list__confirm-cancel,
.notebook-list__confirm-delete {
  flex: none;
  padding: 3px 10px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background: transparent;
  font-size: var(--font-size-aux);
}

.notebook-list__confirm-cancel {
  color: var(--color-text-muted);
}

.notebook-list__confirm-cancel:hover {
  border-color: var(--color-accent);
  color: var(--color-accent);
}

.notebook-list__confirm-delete {
  border-color: var(--color-danger-border);
  color: var(--color-danger);
}

.notebook-list__confirm-delete:hover {
  background-color: var(--color-danger-soft);
}

/* 触屏才放大：桌面保持紧凑 */
@media (pointer: coarse) {
  .notebook-list__create {
    min-width: 44px;
    min-height: 44px;
    padding: 0 12px;
  }

  /* 列表项本身是整行按钮，已接近 44px；显式兜底，防止字号变化后掉到线下 */
  .notebook-list__item {
    min-height: 44px;
  }

  /* 分组标题同样是整行可点的折叠开关 */
  .notebook-list__group-toggle {
    min-height: 44px;
  }

  /* 「⋯」用伪元素把命中区扩到 44，视觉尺寸不变 */
  .notebook-list__trigger::before {
    content: '';
    position: absolute;
    inset: -9px -9px;
  }

  .notebook-list__action,
  .notebook-list__confirm-cancel,
  .notebook-list__confirm-delete {
    min-height: 44px;
    padding: 0 10px;
  }

  .notebook-list__rename {
    min-height: 44px;
  }
}
</style>
