<script setup lang="ts">
import { computed } from 'vue'
import { useChatStore } from '../../stores/chat'
import {
  buildConversationMarkdown,
  conversationTitle,
  downloadMarkdown,
  exportFileName,
} from '../../lib/conversation-export'
import LearningPathToggle from '../LearningPathToggle/index.vue'
import InputBar from './InputBar.vue'
import MessageList from './MessageList.vue'

const chatStore = useChatStore()

/** 一条消息都没有时没有可导出的内容 */
const canExport = computed<boolean>(() =>
  chatStore.messages.some((message) => message.content.trim().length > 0),
)

/** 当前会话导出为 Markdown：标题 + 每条消息的角色 / 时间 / 正文 */
function exportConversation(): void {
  const title = conversationTitle(chatStore.currentConversation?.title, chatStore.messages)
  downloadMarkdown(exportFileName(title), buildConversationMarkdown(title, chatStore.messages))
}
</script>

<template>
  <section class="chat-box" :data-stage="chatStore.currentStage?.id ?? undefined" aria-label="对话">
    <header class="chat-box__header">
      <div class="chat-box__heading">
        <h2 class="chat-box__title">对话</h2>
        <button
          type="button"
          class="chat-box__export"
          :disabled="!canExport"
          title="导出当前会话为 Markdown"
          @click="exportConversation"
        >
          导出 .md
        </button>
      </div>
    </header>

    <p v-if="chatStore.isLoading" class="chat-box__waiting" role="status">
      <span class="chat-box__stage">
        {{ chatStore.stageLabel ? `正在${chatStore.stageLabel}…` : '正在思考…' }}
      </span>
      <span class="chat-box__waiting-hint">已等待 {{ chatStore.elapsedSeconds }} 秒（可取消）</span>
    </p>

    <p v-if="chatStore.cancelled" class="chat-box__cancelled" role="status">
      已取消本次提问
    </p>

    <p v-if="chatStore.interrupted" class="chat-box__interrupted" role="alert">
      {{
        chatStore.incomplete
          ? (chatStore.errorMessage ?? '回答可能不完整，可重试')
          : '连接中断，已保留已生成的内容，可重新发送重试'
      }}
    </p>

    <p v-else-if="chatStore.errorMessage" class="chat-box__error" role="alert">
      {{ chatStore.errorMessage }}
    </p>

    <MessageList />
    <div class="chat-box__mode-bar">
      <span class="chat-box__mode-label">回答模式</span>
      <LearningPathToggle />
    </div>
    <InputBar />
  </section>
</template>

<style scoped>
.chat-box__mode-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  padding: 6px 16px 0;
  background-color: var(--color-bg);
}

.chat-box__mode-label {
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
}

.chat-box__waiting {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 8px;
  margin: 0;
  padding: 6px 16px;
  font-size: var(--font-size-ui);
  color: var(--color-text-muted);
  background-color: var(--color-surface-2);
  border-bottom: 1px solid var(--color-border);
}

.chat-box__stage {
  color: var(--color-text);
}

.chat-box__waiting-hint {
  opacity: 0.7;
}

.chat-box__cancelled {
  margin: 0;
  padding: 6px 16px;
  font-size: var(--font-size-ui);
  color: var(--color-text-muted);
  border-bottom: 1px solid var(--color-border);
}

.chat-box__interrupted {
  margin: 0;
  padding: 8px 16px;
  border-bottom: 1px solid var(--color-border);
  background-color: rgba(251, 191, 36, 0.12);
  color: #fbbf24;
  font-size: var(--font-size-aux);
}

.chat-box {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  background-color: var(--color-bg);
}

/* 标题 + 导出靠左成组，学习路径切换靠右；窄屏放不下就整体换行 */
.chat-box__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  padding: 10px 16px;
  border-bottom: 1px solid var(--color-border);
}

.chat-box__heading {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.chat-box__title {
  margin: 0;
  font-size: var(--font-size-title);
  font-weight: 600;
  letter-spacing: 0.3px;
}

.chat-box__export {
  position: relative;
  padding: 2px 8px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
}

.chat-box__export:hover:not(:disabled) {
  border-color: var(--color-accent);
  color: var(--color-accent);
}

.chat-box__export:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.chat-box__error {
  margin: 0;
  padding: 8px 16px;
  border-bottom: 1px solid var(--color-border);
  background-color: rgba(248, 113, 113, 0.12);
  color: var(--color-danger);
  font-size: var(--font-size-aux);
}

/* 触屏才放大命中区域：导出按钮只有一行字高，用伪元素扩到 44，视觉尺寸不变 */
@media (pointer: coarse) {
  .chat-box__export::before {
    content: '';
    position: absolute;
    inset: -12px -10px;
  }
}
</style>
