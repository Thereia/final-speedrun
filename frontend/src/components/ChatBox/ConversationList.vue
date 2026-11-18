<script setup lang="ts">
import type { ConversationSummary } from '../../types'

const props = defineProps<{
  conversations: ConversationSummary[]
  activeConversationId: string | null
  loading: boolean
}>()

const emit = defineEmits<{
  select: [conversationId: string]
  create: []
}>()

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
      <li v-for="conversation in props.conversations" :key="conversation.conversation_id">
        <button
          type="button"
          class="conversation-list__item"
          :class="{
            'conversation-list__item--active':
              conversation.conversation_id === props.activeConversationId,
          }"
          :aria-current="
            conversation.conversation_id === props.activeConversationId ? 'true' : undefined
          "
          @click="emit('select', conversation.conversation_id)"
        >
          <span class="conversation-list__item-title">{{ titleOf(conversation) }}</span>
          <span class="conversation-list__item-meta">
            {{ conversation.message_count }} 条
            <template v-if="formatTime(conversation.last_message_at)">
              · {{ formatTime(conversation.last_message_at) }}
            </template>
          </span>
        </button>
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

.conversation-list__item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  width: 100%;
  padding: 7px 12px;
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
}
</style>
