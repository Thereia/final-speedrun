<script setup lang="ts">
import { useChatStore } from '../../stores/chat'
import LearningPathToggle from '../LearningPathToggle/index.vue'
import InputBar from './InputBar.vue'
import MessageList from './MessageList.vue'

const chatStore = useChatStore()
</script>

<template>
  <section class="chat-box" :data-stage="chatStore.currentStage?.id ?? undefined" aria-label="对话">
    <header class="chat-box__header">
      <h2 class="chat-box__title">对话</h2>
      <!-- 三条学习路径是产品的核心承诺，但重构工作区时这个切换器被漏掉了，
           导致 learning_path 永远发默认值 C，A/B 两条分支在界面上完全不可达 -->
      <LearningPathToggle />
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
      连接中断，已保留已生成的内容，可重新发送重试
    </p>

    <p v-else-if="chatStore.errorMessage" class="chat-box__error" role="alert">
      {{ chatStore.errorMessage }}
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

.chat-box__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 16px;
  border-bottom: 1px solid var(--color-border);
}

.chat-box__title {
  margin: 0;
  font-size: var(--font-size-title);
  font-weight: 600;
  letter-spacing: 0.3px;
}

.chat-box__error {
  margin: 0;
  padding: 8px 16px;
  border-bottom: 1px solid var(--color-border);
  background-color: rgba(248, 113, 113, 0.12);
  color: var(--color-danger);
  font-size: var(--font-size-aux);
}
</style>
