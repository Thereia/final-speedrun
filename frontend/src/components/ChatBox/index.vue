<script setup lang="ts">
import { useChatStore } from '../../stores/chat'
import InputBar from './InputBar.vue'
import MessageList from './MessageList.vue'

const chatStore = useChatStore()
</script>

<template>
  <section class="chat-box" aria-label="对话">
    <header class="chat-box__header">
      <h2 class="chat-box__title">对话</h2>
      <span v-if="chatStore.sessionId" class="chat-box__session">
        会话 {{ chatStore.sessionId.slice(0, 8) }}
      </span>
    </header>

    <p v-if="chatStore.errorMessage" class="chat-box__error" role="alert">
      {{ chatStore.errorMessage }}
    </p>

    <MessageList />
    <InputBar />
  </section>
</template>

<style scoped>
.chat-box {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  background-color: var(--color-bg);
}

.chat-box__header {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 16px;
  border-bottom: 1px solid var(--color-border);
}

.chat-box__title {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.3px;
}

.chat-box__session {
  font-size: 11px;
  color: var(--color-text-muted);
  font-family: 'JetBrains Mono', 'Cascadia Code', Consolas, monospace;
}

.chat-box__error {
  margin: 0;
  padding: 8px 16px;
  border-bottom: 1px solid var(--color-border);
  background-color: rgba(248, 113, 113, 0.12);
  color: var(--color-danger);
  font-size: 12px;
}
</style>
