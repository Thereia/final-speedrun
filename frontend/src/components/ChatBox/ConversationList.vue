<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'
import type { ConversationSummary } from '../../types'

const props = defineProps<{
  conversations: ConversationSummary[]
  activeConversationId: string | null
  loading: boolean
}>()

const emit = defineEmits<{
  select: [conversationId: string]
  create: []
  rename: [conversationId: string, title: string]
  pin: [conversationId: string, pinned: boolean]
  archive: [conversationId: string, archived: boolean]
  remove: [conversationId: string]
}>()

/** 行内展开的三种状态：菜单 / 重命名 / 删除确认 */
type RowMode = 'menu' | 'rename' | 'confirm'

const rowMode = ref<{ id: string; mode: RowMode } | null>(null)
const draftTitle = ref('')
const renameInputRef = ref<HTMLInputElement[]>([])
const confirmCancelRef = ref<HTMLButtonElement[]>([])

/** 已归档分组默认折叠：归档是低频操作，不喧宾夺主 */
const archivedOpen = ref(false)

/** 列表条目：普通会话行，或列表底部的「已归档（N）」分组标题 */
type ListEntry =
  | { kind: 'conversation'; conversation: ConversationSummary }
  | { kind: 'archived-header'; count: number }

const archivedConversations = computed<ConversationSummary[]>(() =>
  props.conversations.filter((conversation) => conversation.is_archived),
)

/**
 * 把两组会话摊平成一个列表：未归档照旧在前，归档分组标题在底部。
 * 行内状态机（rowMode）按会话 id 判断，两组共用同一套重命名 / 确认逻辑。
 */
const entries = computed<ListEntry[]>(() => {
  const list: ListEntry[] = props.conversations
    .filter((conversation) => !conversation.is_archived)
    .map((conversation) => ({ kind: 'conversation' as const, conversation }))
  if (archivedConversations.value.length === 0) {
    return list
  }
  list.push({ kind: 'archived-header', count: archivedConversations.value.length })
  if (archivedOpen.value) {
    for (const conversation of archivedConversations.value) {
      list.push({ kind: 'conversation', conversation })
    }
  }
  return list
})

function entryKey(entry: ListEntry): string {
  return entry.kind === 'conversation'
    ? entry.conversation.conversation_id
    : 'conversation-list-archived'
}

/** 历史会话标题可能为空（老数据）；给个可读兜底 */
function titleOf(conversation: ConversationSummary): string {
  const title = conversation.title?.trim()
  return title && title.length > 0 ? title : '未命名对话'
}

/** 列表只显示到分钟，而不是完整 ISO 串 */
function formatTime(iso: string | null): string {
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

function isRow(conversation: ConversationSummary, mode: RowMode): boolean {
  return rowMode.value?.id === conversation.conversation_id && rowMode.value.mode === mode
}

function closeRow(): void {
  rowMode.value = null
  draftTitle.value = ''
}

function onSelect(conversation: ConversationSummary): void {
  closeRow()
  emit('select', conversation.conversation_id)
}

function toggleMenu(conversation: ConversationSummary): void {
  if (isRow(conversation, 'menu')) {
    closeRow()
    return
  }
  rowMode.value = { id: conversation.conversation_id, mode: 'menu' }
  draftTitle.value = ''
}

function togglePin(conversation: ConversationSummary): void {
  closeRow()
  emit('pin', conversation.conversation_id, !conversation.is_pinned)
}

/** 分组标题只负责折叠 / 展开；收起时顺手关掉行内菜单，别让焦点留在看不见的行上 */
function toggleArchived(): void {
  closeRow()
  archivedOpen.value = !archivedOpen.value
}

/** 归档 / 取消归档：行会换到另一组，当前会话不跟着切 */
function toggleArchive(conversation: ConversationSummary): void {
  closeRow()
  emit('archive', conversation.conversation_id, !conversation.is_archived)
}

async function startRename(conversation: ConversationSummary): Promise<void> {
  draftTitle.value = titleOf(conversation)
  rowMode.value = { id: conversation.conversation_id, mode: 'rename' }
  await nextTick()
  renameInputRef.value?.[0]?.focus()
  renameInputRef.value?.[0]?.select()
}

/**
 * 改名提交口径：Enter 提交、Esc 取消、失焦提交。
 * 失焦提交前会先把编辑态收起来，避免「Esc 之后又触发一次 blur 提交」。
 */
function commitRename(conversation: ConversationSummary): void {
  if (!isRow(conversation, 'rename')) {
    return
  }
  const next = draftTitle.value.trim()
  const current = (conversation.title ?? '').trim()
  closeRow()
  if (next.length === 0 || next === current) {
    // 空标题后端会 422，这里直接当取消；没改也不用发请求
    return
  }
  emit('rename', conversation.conversation_id, next)
}

function cancelRename(): void {
  closeRow()
}

async function askDelete(conversation: ConversationSummary): Promise<void> {
  rowMode.value = { id: conversation.conversation_id, mode: 'confirm' }
  draftTitle.value = ''
  await nextTick()
  // 把焦点放到「取消」上：删错了只需要一次回车/空格就能退出来
  confirmCancelRef.value?.[0]?.focus()
}

function cancelDelete(): void {
  closeRow()
}

function confirmDelete(conversation: ConversationSummary): void {
  closeRow()
  emit('remove', conversation.conversation_id)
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
  if (target?.closest('.conversation-list__row')) {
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
  <section class="conversation-list" aria-label="历史会话">
    <header class="conversation-list__header">
      <h2 class="conversation-list__title">会话</h2>
      <button type="button" class="conversation-list__create" @click="emit('create')">
        新对话
      </button>
    </header>

    <p v-if="props.loading && props.conversations.length === 0" class="conversation-list__status">
      加载中…
    </p>

    <p v-else-if="props.conversations.length === 0" class="conversation-list__status">
      还没有历史会话，直接提问即可开始。
    </p>

    <ul v-else class="conversation-list__items">
      <li
        v-for="entry in entries"
        :key="entryKey(entry)"
        class="conversation-list__row"
        :class="{ 'conversation-list__row--group': entry.kind === 'archived-header' }"
        @keydown.esc.stop="closeRow"
      >
        <!-- 已归档分组标题：默认折叠，点整行展开 / 收起 -->
        <button
          v-if="entry.kind === 'archived-header'"
          type="button"
          class="conversation-list__group-toggle"
          :aria-expanded="archivedOpen"
          @click="toggleArchived"
        >
          <span class="conversation-list__group-title">已归档（{{ entry.count }}）</span>
          <span class="conversation-list__group-caret" aria-hidden="true">{{
            archivedOpen ? '▾' : '▸'
          }}</span>
        </button>

        <template v-else>
          <!-- 重命名：行内 input，Enter 提交 / Esc 取消 / 失焦提交 -->
          <div
            v-if="isRow(entry.conversation, 'rename')"
            class="conversation-list__rename-row"
          >
            <input
              ref="renameInputRef"
              v-model="draftTitle"
              class="conversation-list__rename"
              maxlength="100"
              aria-label="会话标题"
              @keydown.enter.prevent="commitRename(entry.conversation)"
              @keydown.esc.prevent.stop="cancelRename"
              @blur="commitRename(entry.conversation)"
            />
          </div>

          <!-- 删除确认：自绘，不用系统 confirm -->
          <div
            v-else-if="isRow(entry.conversation, 'confirm')"
            class="conversation-list__confirm"
            role="group"
            aria-label="确认删除会话"
          >
            <span class="conversation-list__confirm-text">确认删除？</span>
            <button
              ref="confirmCancelRef"
              type="button"
              class="conversation-list__confirm-cancel"
              @click="cancelDelete"
            >
              取消
            </button>
            <button
              type="button"
              class="conversation-list__confirm-delete"
              @click="confirmDelete(entry.conversation)"
            >
              删除
            </button>
          </div>

          <template v-else>
            <!-- 触发器相对「这一行标题」定位：菜单展开后行变高，⋯ 不能跟着跑到菜单那一行 -->
            <div class="conversation-list__head">
              <button
                type="button"
                class="conversation-list__item"
                :class="{
                  'conversation-list__item--active':
                    entry.conversation.conversation_id === props.activeConversationId,
                }"
                :aria-current="
                  entry.conversation.conversation_id === props.activeConversationId
                    ? 'true'
                    : undefined
                "
                @click="onSelect(entry.conversation)"
              >
                <span class="conversation-list__item-title">{{
                  titleOf(entry.conversation)
                }}</span>
                <span class="conversation-list__item-meta">
                  <!-- 归档组不显示置顶标记：置顶是「工作集」里的排序手段，归档后没有意义 -->
                  <span
                    v-if="entry.conversation.is_pinned && !entry.conversation.is_archived"
                    class="conversation-list__pin"
                    >已置顶</span
                  >
                  {{ entry.conversation.message_count }} 条
                  <template v-if="formatTime(entry.conversation.last_message_at)">
                    · {{ formatTime(entry.conversation.last_message_at) }}
                  </template>
                </span>
              </button>

              <button
                type="button"
                class="conversation-list__trigger"
                :class="{
                  'conversation-list__trigger--open': isRow(entry.conversation, 'menu'),
                }"
                aria-haspopup="menu"
                :aria-expanded="isRow(entry.conversation, 'menu')"
                :aria-label="`会话操作：${titleOf(entry.conversation)}`"
                @click="toggleMenu(entry.conversation)"
              >
                ⋯
              </button>
            </div>

            <!-- 菜单就地展开，不做浮层：侧栏可滚动，浮层容易被裁掉一半 -->
            <div
              v-if="isRow(entry.conversation, 'menu')"
              class="conversation-list__actions"
              role="menu"
            >
              <!-- 已归档行只保留「取消归档 / 删除」：重命名与置顶在归档分组里没有意义 -->
              <template v-if="!entry.conversation.is_archived">
                <button
                  type="button"
                  role="menuitem"
                  class="conversation-list__action"
                  @click="startRename(entry.conversation)"
                >
                  重命名
                </button>
                <button
                  type="button"
                  role="menuitem"
                  class="conversation-list__action"
                  @click="togglePin(entry.conversation)"
                >
                  {{ entry.conversation.is_pinned ? '取消置顶' : '置顶' }}
                </button>
                <button
                  type="button"
                  role="menuitem"
                  class="conversation-list__action"
                  @click="toggleArchive(entry.conversation)"
                >
                  归档
                </button>
              </template>
              <template v-else>
                <button
                  type="button"
                  role="menuitem"
                  class="conversation-list__action"
                  @click="toggleArchive(entry.conversation)"
                >
                  取消归档
                </button>
              </template>
              <button
                type="button"
                role="menuitem"
                class="conversation-list__action conversation-list__action--danger"
                @click="askDelete(entry.conversation)"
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
.conversation-list {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  min-height: 0;
}

.conversation-list__header {
  display: flex;
  flex: none;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 12px;
  border-bottom: 1px solid var(--color-border);
}

.conversation-list__title {
  margin: 0;
  font-size: var(--font-size-title);
  font-weight: 600;
  letter-spacing: 0.3px;
}

.conversation-list__create {
  padding: 3px 9px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--color-text-muted);
  font-size: var(--font-size-ui);
}

.conversation-list__create:hover {
  border-color: var(--color-accent);
  color: var(--color-accent);
}

.conversation-list__status {
  margin: 0;
  padding: 12px;
  color: var(--color-text-muted);
  font-size: var(--font-size-ui);
  line-height: 1.6;
}

.conversation-list__items {
  flex: 1;
  margin: 0;
  padding: 4px 0;
  overflow-y: auto;
  list-style: none;
}

.conversation-list__row {
  position: relative;
}

/* 已归档分组：用一条分隔线与上面的未归档会话分开 */
.conversation-list__row--group {
  margin-top: 4px;
  border-top: 1px solid var(--color-border);
}

.conversation-list__group-toggle {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
  padding: 8px 12px;
  border: none;
  background: transparent;
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
  text-align: left;
}

.conversation-list__group-toggle:hover {
  background-color: var(--color-surface-3);
  color: var(--color-text);
}

.conversation-list__group-title {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.conversation-list__group-caret {
  flex: none;
  font-size: 10px;
}

/* 标题 + 触发器是一个定位整体；菜单展开只加在这之下 */
.conversation-list__head {
  position: relative;
}

.conversation-list__item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  width: 100%;
  /* 右侧给「⋯」让位，标题不会被按钮压住 */
  padding: 7px 40px 7px 12px;
  border: none;
  background: transparent;
  text-align: left;
}

.conversation-list__item:hover {
  background-color: var(--color-surface-3);
}

.conversation-list__item--active {
  background-color: var(--color-accent-soft);
  box-shadow: inset 2px 0 0 var(--color-accent);
}

.conversation-list__item-title {
  overflow: hidden;
  color: var(--color-text);
  font-size: var(--font-size-ui);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.conversation-list__item--active .conversation-list__item-title {
  color: var(--color-accent);
}

.conversation-list__item-meta {
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
}

.conversation-list__pin {
  margin-right: 4px;
  color: var(--color-accent);
}

.conversation-list__trigger {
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

.conversation-list__trigger:hover,
.conversation-list__trigger--open {
  background-color: var(--color-surface-3);
  color: var(--color-text);
}

/* 菜单就地展开：不覆盖内容、不会被侧栏的滚动容器裁掉 */
.conversation-list__actions {
  display: flex;
  gap: 6px;
  padding: 0 12px 8px;
}

.conversation-list__action {
  flex: 1;
  padding: 3px 8px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background: var(--color-surface-2);
  color: var(--color-text);
  font-size: var(--font-size-aux);
}

.conversation-list__action:hover {
  border-color: var(--color-accent);
  color: var(--color-accent);
}

.conversation-list__action--danger {
  color: var(--color-danger);
}

.conversation-list__action--danger:hover {
  border-color: rgba(248, 113, 113, 0.5);
  color: var(--color-danger);
}

.conversation-list__rename-row {
  padding: 6px 12px;
}

.conversation-list__rename {
  width: 100%;
  padding: 5px 8px;
  border: 1px solid var(--color-accent);
  border-radius: var(--radius-sm);
  background-color: var(--color-bg);
  color: var(--color-text);
  font-size: var(--font-size-ui);
  outline: none;
}

.conversation-list__confirm {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 12px;
}

.conversation-list__confirm-text {
  flex: 1;
  color: var(--color-danger);
  font-size: var(--font-size-ui);
}

.conversation-list__confirm-cancel,
.conversation-list__confirm-delete {
  flex: none;
  padding: 3px 10px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background: transparent;
  font-size: var(--font-size-aux);
}

.conversation-list__confirm-cancel {
  color: var(--color-text-muted);
}

.conversation-list__confirm-cancel:hover {
  border-color: var(--color-accent);
  color: var(--color-accent);
}

.conversation-list__confirm-delete {
  border-color: rgba(248, 113, 113, 0.5);
  color: var(--color-danger);
}

.conversation-list__confirm-delete:hover {
  background-color: rgba(248, 113, 113, 0.12);
}

/* 触屏才放大：桌面保持紧凑 */
@media (pointer: coarse) {
  .conversation-list__create {
    min-width: 44px;
    min-height: 44px;
    padding: 0 12px;
  }

  /* 列表项本身是整行按钮，已接近 44px；显式兜底，防止字号变化后掉到线下 */
  .conversation-list__item {
    min-height: 44px;
  }

  /* 分组标题同样是整行可点的折叠开关 */
  .conversation-list__group-toggle {
    min-height: 44px;
  }

  /* 「⋯」用伪元素把命中区扩到 44，视觉尺寸不变 */
  .conversation-list__trigger::before {
    content: '';
    position: absolute;
    inset: -9px -9px;
  }

  .conversation-list__action,
  .conversation-list__confirm-cancel,
  .conversation-list__confirm-delete {
    min-height: 44px;
    padding: 0 10px;
  }

  .conversation-list__rename {
    min-height: 44px;
  }
}
</style>
