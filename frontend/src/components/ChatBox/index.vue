<script setup lang="ts">
import { computed } from 'vue'
import { useNotebooksStore } from '../../stores/notebooks'
import {
  buildConversationMarkdown,
  conversationTitle,
  downloadMarkdown,
  exportFileName,
} from '../../lib/conversation-export'
import InputBar from './InputBar.vue'
import MessageList from './MessageList.vue'

const notebooksStore = useNotebooksStore()

const chatTitle = computed(() => notebooksStore.currentNotebook?.title ?? '新对话')
/** 顶部资料统计按类别拆开：课件 / 试卷各自计数，不合并成「N 份资料」 */
const materialCount = computed(
  () => notebooksStore.files.filter((file) => file.category !== 'exam').length,
)
const examCount = computed(
  () => notebooksStore.files.filter((file) => file.category === 'exam').length,
)

/** 一条消息都没有时没有可导出的内容 */
const canExport = computed<boolean>(() =>
  notebooksStore.messages.some((message) => message.content.trim().length > 0),
)

/** 当前对话导出为 Markdown：标题 + 每条消息的角色 / 时间 / 正文 */
function exportConversation(): void {
  const title = conversationTitle(notebooksStore.currentNotebook?.title, notebooksStore.messages)
  downloadMarkdown(
    exportFileName(title),
    buildConversationMarkdown(title, notebooksStore.messages),
  )
}
</script>

<template>
  <section class="chat-box" :data-stage="notebooksStore.currentStage?.id ?? undefined" aria-label="对话">
    <header class="chat-box__header">
      <h2 class="chat-box__title">{{ chatTitle }}</h2>
      <span class="chat-box__chip"
        >{{ materialCount }} 份课件 · {{ examCount }} 份试卷</span
      >
      <button
        type="button"
        class="chat-box__export"
        :disabled="!canExport"
        title="导出当前对话为 Markdown"
        @click="exportConversation"
      >
        导出 .md
      </button>
    </header>

    <p v-if="notebooksStore.isLoading" class="chat-box__waiting" role="status">
      <span class="chat-box__stage">
        {{ notebooksStore.stageLabel ? `正在${notebooksStore.stageLabel}…` : '正在思考…' }}
      </span>
      <span class="chat-box__waiting-hint">已等待 {{ notebooksStore.elapsedSeconds }} 秒（可取消）</span>
    </p>

    <p v-if="notebooksStore.cancelled" class="chat-box__cancelled" role="status">
      已取消本次提问
    </p>

    <p v-if="notebooksStore.interrupted" class="chat-box__interrupted" role="alert">
      {{
        notebooksStore.incomplete
          ? (notebooksStore.errorMessage ?? '回答可能不完整，可重试')
          : '连接中断，已保留已生成的内容，可重新发送重试'
      }}
    </p>

    <p v-else-if="notebooksStore.errorMessage" class="chat-box__error" role="alert">
      {{ notebooksStore.errorMessage }}
    </p>

    <MessageList />
    <InputBar />
  </section>
</template>

<style scoped>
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
  background-color: var(--color-warning-soft);
  color: var(--color-warning);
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
  flex: none;
  align-items: center;
  gap: 10px;
  padding: 11px 22px;
  border-bottom: 1px solid var(--color-border);
}

.chat-box__title {
  margin: 0;
  overflow: hidden;
  color: var(--color-text);
  font-size: 13.5px;
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.chat-box__chip {
  flex: none;
  padding: 2px 9px;
  border: 1px solid var(--color-border);
  border-radius: 20px;
  color: var(--color-text-muted);
  font-size: 11.5px;
}

.chat-box__export {
  position: relative;
  flex: none;
  margin-left: auto;
  padding: 2px 6px;
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--color-text-muted);
  font-size: 11.5px;
}

.chat-box__export:hover:not(:disabled) {
  color: var(--color-text);
  background-color: var(--color-surface-2);
}

.chat-box__export:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.chat-box__error {
  margin: 0;
  padding: 8px 16px;
  border-bottom: 1px solid var(--color-border);
  background-color: var(--color-danger-soft);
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
