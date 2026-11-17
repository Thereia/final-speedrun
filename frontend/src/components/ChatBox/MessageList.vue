<script setup lang="ts">
import { nextTick, onMounted, ref, watch } from 'vue'
import { useChatStore } from '../../stores/chat'
import { renderMarkdown } from '../../lib/markdown'
import SourceList from './SourceList.vue'

const chatStore = useChatStore()
const listRef = ref<HTMLElement | null>(null)

function scrollToBottom(): void {
  void nextTick(() => {
    const el = listRef.value
    if (el) {
      el.scrollTop = el.scrollHeight
    }
  })
}

// token 追加时内容长度变化也要跟着滚，否则用户看不到最新一行
watch(
  () => [
    chatStore.messages.length,
    chatStore.isLoading,
    chatStore.messages[chatStore.messages.length - 1]?.content.length ?? 0,
  ],
  () => scrollToBottom(),
  { flush: 'post' },
)

onMounted(scrollToBottom)
</script>

<template>
  <div ref="listRef" class="message-list" role="log" aria-live="polite" aria-label="对话消息">
    <p v-if="chatStore.messages.length === 0 && !chatStore.isLoading" class="message-list__empty">
      直接提问即可：回答会基于本笔记本内的全部文件。
    </p>

    <article
      v-for="message in chatStore.messages"
      :key="message.id"
      class="msg"
      :class="`msg--${message.role}`"
    >
      <div class="msg__bubble">
        <div
          v-if="message.role === 'assistant'"
          class="md-body"
          v-html="renderMarkdown(message.content)"
        />
        <p v-else class="msg__text">{{ message.content }}</p>
        <span
          v-if="message.streaming && message.content.length === 0"
          class="msg__caret"
          aria-hidden="true"
        />
      </div>

      <SourceList
        v-if="message.role === 'assistant' && message.sources?.length"
        :sources="message.sources"
      />

      <div v-if="message.role === 'assistant' && message.knowledge_points?.length" class="msg__chips">
        <span v-for="point in message.knowledge_points" :key="point" class="chip">{{ point }}</span>
      </div>
    </article>
  </div>
</template>

<style scoped>
.message-list {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 14px;
  min-height: 0;
  padding: 16px;
  overflow-y: auto;
}

.message-list__empty {
  margin: auto;
  font-size: 13px;
  color: var(--color-text-muted);
}

.msg {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-width: 86%;
}

.msg--user {
  align-self: flex-end;
  align-items: flex-end;
}

.msg--assistant {
  align-self: flex-start;
  align-items: flex-start;
}

.msg__bubble {
  padding: 10px 12px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  font-size: 13.5px;
  line-height: 1.65;
  overflow-wrap: anywhere;
}

.msg--user .msg__bubble {
  background-color: var(--color-accent-soft);
  border-color: rgba(79, 156, 249, 0.5);
}

.msg--assistant .msg__bubble {
  background-color: var(--color-surface);
}

.msg__text {
  margin: 0;
  white-space: pre-wrap;
}

/* 首字未到时的等待光标：让空气泡也有「正在写」的信号 */
.msg__caret {
  display: inline-block;
  width: 7px;
  height: 13px;
  border-radius: 2px;
  background-color: var(--color-accent);
  animation: caret-blink 1s steps(2, start) infinite;
}

@keyframes caret-blink {
  0%,
  100% {
    opacity: 0.25;
  }

  50% {
    opacity: 1;
  }
}

.msg__chips {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.chip {
  padding: 1px 8px;
  border: 1px solid var(--color-border);
  border-radius: 999px;
  background-color: var(--color-surface-2);
  color: var(--color-text-muted);
  font-size: 11px;
}

/* AI 回复的 Markdown 样式（v-html 内容需要 :deep 穿透 scoped） */
.md-body :deep(h1),
.md-body :deep(h2),
.md-body :deep(h3),
.md-body :deep(h4) {
  margin: 14px 0 8px;
  font-size: 15px;
  line-height: 1.4;
}

.md-body :deep(h1:first-child),
.md-body :deep(h2:first-child),
.md-body :deep(h3:first-child),
.md-body :deep(p:first-child) {
  margin-top: 0;
}

.md-body :deep(p) {
  margin: 0 0 8px;
}

.md-body :deep(p:last-child) {
  margin-bottom: 0;
}

.md-body :deep(ul),
.md-body :deep(ol) {
  margin: 0 0 8px;
  padding-left: 20px;
}

.md-body :deep(li) {
  margin: 2px 0;
}

.md-body :deep(code) {
  padding: 1px 5px;
  border-radius: 4px;
  background-color: rgba(255, 255, 255, 0.08);
  font-family: 'JetBrains Mono', 'Cascadia Code', Consolas, monospace;
  font-size: 12.5px;
}

.md-body :deep(pre) {
  margin: 8px 0;
  padding: 10px 12px;
  overflow-x: auto;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: var(--color-bg);
}

.md-body :deep(pre code) {
  padding: 0;
  background: transparent;
}

.md-body :deep(blockquote) {
  margin: 8px 0;
  padding: 4px 10px;
  border-left: 3px solid var(--color-accent);
  color: var(--color-text-muted);
}

.md-body :deep(a) {
  color: var(--color-accent);
}

.md-body :deep(table) {
  width: 100%;
  margin: 8px 0;
  border-collapse: collapse;
  font-size: 12.5px;
}

.md-body :deep(th),
.md-body :deep(td) {
  padding: 4px 8px;
  border: 1px solid var(--color-border);
  text-align: left;
}

.md-body :deep(th) {
  background-color: var(--color-surface-2);
}

.md-body :deep(hr) {
  margin: 12px 0;
  border: none;
  border-top: 1px solid var(--color-border);
}
</style>
