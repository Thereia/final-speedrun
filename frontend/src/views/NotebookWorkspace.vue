<script setup lang="ts">
import { computed, onMounted } from 'vue'
import ChatBox from '../components/ChatBox/index.vue'
import ConversationList from '../components/ChatBox/ConversationList.vue'
import FilePanel from '../components/FilePanel/index.vue'
import { useChatStore } from '../stores/chat'
import { useNotebooksStore } from '../stores/notebooks'

const props = defineProps<{ notebookId: string }>()
const emit = defineEmits<{ back: [] }>()

const notebooksStore = useNotebooksStore()
const chatStore = useChatStore()

/** 列表里已有摘要时先用它显示标题，详情回来后再覆盖，避免标题闪空 */
const summary = computed(() =>
  notebooksStore.notebooks.find((notebook) => notebook.notebook_id === props.notebookId),
)
const title = computed(
  () => notebooksStore.currentNotebook?.title ?? summary.value?.title ?? '笔记本',
)
const files = computed(() => notebooksStore.files)

onMounted(() => {
  void notebooksStore.fetchNotebook(props.notebookId)
  // 切到本笔记本：拉会话列表，并恢复上次打开的会话与消息
  void chatStore.loadForNotebook(props.notebookId)
})

function selectConversation(conversationId: string): void {
  void chatStore.selectConversation(conversationId)
}

function newConversation(): void {
  chatStore.startNewConversation()
}

/** 会话管理的动作交给 store：重命名 / 置顶 / 归档 / 删除各自处理 404 与错误文案 */
function renameConversation(conversationId: string, nextTitle: string): void {
  void chatStore.renameConversation(conversationId, nextTitle)
}

function pinConversation(conversationId: string, pinned: boolean): void {
  void chatStore.pinConversation(conversationId, pinned)
}

function archiveConversation(conversationId: string, archived: boolean): void {
  void chatStore.archiveConversation(conversationId, archived)
}

function removeConversation(conversationId: string): void {
  void chatStore.removeConversation(conversationId)
}
</script>

<template>
  <div class="workspace">
    <header class="workspace__header">
      <button type="button" class="workspace__back" @click="emit('back')">← 返回笔记本</button>
      <h1 class="workspace__title" :title="title">{{ title }}</h1>
      <span class="workspace__count">{{ files.length }} 个文件</span>
    </header>

    <div class="workspace__body">
      <aside class="workspace__sidebar" aria-label="笔记本侧栏">
        <FilePanel :notebook-id="props.notebookId" />
        <ConversationList
          :conversations="chatStore.conversations"
          :active-conversation-id="chatStore.activeConversationId"
          :loading="chatStore.isLoadingConversations"
          @select="selectConversation"
          @create="newConversation"
          @rename="renameConversation"
          @pin="pinConversation"
          @archive="archiveConversation"
          @remove="removeConversation"
        />
      </aside>

      <main class="workspace__chat">
        <ChatBox />
      </main>
    </div>
  </div>
</template>

<style scoped>
.workspace {
  display: flex;
  flex-direction: column;
  height: 100%;
  background-color: var(--color-bg);
}

.workspace__header {
  display: flex;
  flex: none;
  align-items: center;
  gap: 12px;
  min-height: 56px;
  padding: 8px 20px;
  border-bottom: 1px solid var(--color-border);
  background-color: var(--color-surface);
}

.workspace__back {
  flex: none;
  padding: 5px 10px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--color-text-muted);
  font-size: var(--font-size-ui);
}

.workspace__back:hover {
  border-color: var(--color-accent);
  color: var(--color-accent);
}

.workspace__title {
  margin: 0;
  overflow: hidden;
  color: var(--color-text);
  font-size: 15px;
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.workspace__count {
  flex: none;
  margin-left: auto;
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
}

.workspace__body {
  display: flex;
  flex: 1;
  min-height: 0;
}

.workspace__sidebar {
  display: flex;
  flex: none;
  flex-direction: column;
  width: 320px;
  min-height: 0;
  overflow: hidden;
  border-right: 1px solid var(--color-border);
  background-color: var(--color-surface);
}

.workspace__chat {
  display: flex;
  flex: 1;
  min-width: 0;
  min-height: 0;
}

@media (max-width: 767px) {
  .workspace__header {
    padding: 8px 12px;
  }

  .workspace__body {
    flex-direction: column;
  }

  .workspace__sidebar {
    width: auto;
    max-height: 45%;
    border-right: none;
    border-bottom: 1px solid var(--color-border);
  }

  .workspace__chat {
    flex: 1;
    min-height: 160px;
  }
}

/* 触屏才放大：桌面保持现在的视觉尺寸（header 至少 56px，放大不会撑高） */
@media (pointer: coarse) {
  .workspace__back {
    min-width: 44px;
    min-height: 44px;
    padding: 0 12px;
  }
}
</style>
