<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from 'vue'
import NotebookCard from '../components/NotebookCard.vue'
import AccountDialog from '../components/ui/AccountDialog.vue'
import ConfirmDialog from '../components/ui/ConfirmDialog.vue'
import TextInputDialog from '../components/ui/TextInputDialog.vue'
import { useAuthStore } from '../stores/auth'
import { useNotebooksStore } from '../stores/notebooks'

const emit = defineEmits<{ open: [notebookId: string] }>()

const auth = useAuthStore()
const notebooksStore = useNotebooksStore()

/** 顶部「新建笔记本」展开的行内表单 */
const isCreating = ref(false)
const newTitle = ref('')
const createInputRef = ref<HTMLInputElement | null>(null)

/** 卡片菜单触发的两个弹层目标；null 表示没打开 */
const renameTarget = ref<{ id: string; title: string } | null>(null)
const deleteTarget = ref<{ id: string; title: string } | null>(null)

/** 账号弹层（改密码 / 删账号） */
const isAccountOpen = ref(false)

/** 文案与原生的 confirm 保持一致，删除后果写全 */
const deleteMessage = computed(() =>
  deleteTarget.value
    ? `确定删除笔记本「${deleteTarget.value.title}」吗？笔记本内的文件会一并移除。`
    : '',
)

onMounted(() => {
  void notebooksStore.fetchNotebooks()
})

function startCreate(): void {
  isCreating.value = true
  newTitle.value = ''
  void nextTick(() => createInputRef.value?.focus())
}

function cancelCreate(): void {
  isCreating.value = false
  newTitle.value = ''
}

async function submitCreate(): Promise<void> {
  const created = await notebooksStore.createNotebook(newTitle.value)
  if (!created) {
    // 失败时留在列表，错误文案由 store.errorMessage 渲染
    return
  }
  isCreating.value = false
  newTitle.value = ''
  // 新笔记本是空的，停在列表只会让用户再点一次；复用卡片的 open 事件直接进工作区
  emit('open', created.notebook_id)
}

function onCardRename(notebookId: string, title: string): void {
  renameTarget.value = { id: notebookId, title }
}

/** 空值/取消都不会到这里：弹层在确认按钮上就禁用了空白输入 */
function onRenameConfirm(value: string): void {
  const target = renameTarget.value
  renameTarget.value = null
  if (!target || value.trim().length === 0) {
    return
  }
  void notebooksStore.renameNotebook(target.id, value)
}

function onCardDelete(notebookId: string, title: string): void {
  deleteTarget.value = { id: notebookId, title }
}

function onDeleteConfirm(): void {
  const target = deleteTarget.value
  deleteTarget.value = null
  if (!target) {
    return
  }
  void notebooksStore.deleteNotebook(target.id)
}

function logout(): void {
  auth.logout()
}
</script>

<template>
  <div class="notebooks-home">
    <header class="notebooks-home__header">
      <div class="notebooks-home__brand">
        <h1 class="notebooks-home__title">Final Speedrun</h1>
        <p class="notebooks-home__subtitle">多路径智能学习助手</p>
      </div>

      <div class="notebooks-home__actions">
        <button type="button" class="notebooks-home__primary" @click="startCreate">
          新建笔记本
        </button>
        <button type="button" class="notebooks-home__account" @click="isAccountOpen = true">
          账号
        </button>
        <button type="button" class="notebooks-home__logout" title="退出登录" @click="logout">
          退出
        </button>
      </div>
    </header>

    <main class="notebooks-home__main">
      <form
        v-if="isCreating"
        class="notebooks-home__create"
        @submit.prevent="submitCreate"
        @keydown.esc="cancelCreate"
      >
        <label class="notebooks-home__create-label" for="new-notebook-title">笔记本名称</label>
        <input
          id="new-notebook-title"
          ref="createInputRef"
          v-model="newTitle"
          class="notebooks-home__create-input"
          type="text"
          maxlength="200"
          placeholder="例如：操作系统复习"
          autocomplete="off"
        />
        <button
          type="submit"
          class="notebooks-home__create-submit"
          :disabled="!newTitle.trim() || notebooksStore.isSaving"
        >
          创建
        </button>
        <button type="button" class="notebooks-home__create-cancel" @click="cancelCreate">
          取消
        </button>
      </form>

      <p v-if="notebooksStore.errorMessage" class="notebooks-home__error" role="alert">
        {{ notebooksStore.errorMessage }}
      </p>

      <p v-if="notebooksStore.isLoading" class="notebooks-home__status">加载中…</p>

      <div v-else-if="!notebooksStore.hasNotebooks" class="notebooks-home__empty">
        <p class="notebooks-home__empty-title">还没有笔记本</p>
        <p class="notebooks-home__empty-hint">
          新建一个笔记本，把课程材料传进去，就能基于这些材料提问。
        </p>
        <p class="notebooks-home__empty-hint">
          一个笔记本可以放同一门课的多份 PDF / DOCX。
        </p>
        <button type="button" class="notebooks-home__primary" @click="startCreate">
          新建笔记本
        </button>
      </div>

      <ul v-else class="notebooks-home__grid">
        <li
          v-for="notebook in notebooksStore.notebooks"
          :key="notebook.notebook_id"
          class="notebooks-home__grid-item"
        >
          <NotebookCard
            :notebook="notebook"
            @open="emit('open', $event)"
            @rename="onCardRename"
            @delete="onCardDelete"
          />
        </li>
        <!-- 占位卡和真实卡片同尺寸：只有一本笔记本时页面不至于只剩一张卡片 -->
        <li class="notebooks-home__grid-item">
          <button
            type="button"
            class="notebooks-home__placeholder"
            aria-label="新建笔记本"
            @click="startCreate"
          >
            <span class="notebooks-home__placeholder-plus" aria-hidden="true">+</span>
            <span class="notebooks-home__placeholder-label">新建笔记本</span>
          </button>
        </li>
      </ul>
    </main>

    <TextInputDialog
      :open="renameTarget !== null"
      title="重命名笔记本"
      :initial="renameTarget?.title ?? ''"
      label="笔记本名称"
      @confirm="onRenameConfirm"
      @cancel="renameTarget = null"
    />

    <ConfirmDialog
      :open="deleteTarget !== null"
      title="删除笔记本"
      :message="deleteMessage"
      @confirm="onDeleteConfirm"
      @cancel="deleteTarget = null"
    />

    <AccountDialog :open="isAccountOpen" @close="isAccountOpen = false" />
  </div>
</template>

<style scoped>
.notebooks-home {
  display: flex;
  flex-direction: column;
  height: 100%;
  background-color: var(--color-bg);
}

.notebooks-home__header {
  display: flex;
  flex: none;
  align-items: center;
  gap: 16px;
  height: 56px;
  padding: 0 20px;
  border-bottom: 1px solid var(--color-border);
  background-color: var(--color-surface);
}

.notebooks-home__brand {
  display: flex;
  align-items: baseline;
  gap: 10px;
  min-width: 0;
}

.notebooks-home__title {
  margin: 0;
  font-size: 16px;
  font-weight: 600;
  letter-spacing: 0.2px;
  white-space: nowrap;
}

.notebooks-home__subtitle {
  margin: 0;
  overflow: hidden;
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.notebooks-home__actions {
  display: flex;
  flex: none;
  align-items: center;
  gap: 8px;
  margin-left: auto;
}

.notebooks-home__primary {
  padding: 6px 14px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  background-color: var(--color-accent);
  color: #0b1220;
  font-size: var(--font-size-ui);
  font-weight: 600;
}

.notebooks-home__primary:hover {
  background-color: #6fb0ff;
}

.notebooks-home__account,
.notebooks-home__logout {
  padding: 5px 10px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: transparent;
  color: var(--color-text-muted);
  font-size: var(--font-size-ui);
}

.notebooks-home__account:hover {
  border-color: rgba(79, 156, 249, 0.5);
  color: var(--color-text);
}

.notebooks-home__logout:hover {
  border-color: rgba(248, 113, 113, 0.5);
  color: var(--color-danger);
}

.notebooks-home__main {
  flex: 1;
  min-height: 0;
  padding: 20px;
  overflow-y: auto;
}

.notebooks-home__create {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  margin-bottom: 16px;
  padding: 12px 14px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background-color: var(--color-surface);
}

.notebooks-home__create-label {
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
}

.notebooks-home__create-input {
  flex: 1 1 200px;
  min-width: 0;
  padding: 7px 10px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: var(--color-bg);
  color: var(--color-text);
  font-size: var(--font-size-ui);
}

.notebooks-home__create-input:focus {
  border-color: var(--color-accent);
  outline: none;
}

.notebooks-home__create-submit {
  padding: 7px 14px;
  border: none;
  border-radius: var(--radius-sm);
  background-color: var(--color-accent);
  color: #0b1220;
  font-size: var(--font-size-ui);
  font-weight: 600;
}

.notebooks-home__create-submit:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.notebooks-home__create-cancel {
  padding: 7px 12px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--color-text-muted);
  font-size: var(--font-size-ui);
}

.notebooks-home__error {
  margin: 0 0 14px;
  padding: 8px 12px;
  border: 1px solid rgba(248, 113, 113, 0.4);
  border-radius: var(--radius-sm);
  background-color: rgba(248, 113, 113, 0.1);
  color: var(--color-danger);
  font-size: var(--font-size-ui);
}

.notebooks-home__status {
  margin: 24px 0;
  color: var(--color-text-muted);
  font-size: var(--font-size-ui);
}

.notebooks-home__empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  margin: 48px auto 0;
  padding: 32px 20px;
  max-width: 420px;
  border: 1px dashed var(--color-border);
  border-radius: var(--radius-md);
  text-align: center;
}

.notebooks-home__empty-title {
  margin: 0;
  color: var(--color-text);
  font-size: var(--font-size-title);
  font-weight: 600;
}

.notebooks-home__empty-hint {
  margin: 0 0 6px;
  color: var(--color-text-muted);
  font-size: var(--font-size-ui);
  line-height: 1.6;
}

.notebooks-home__grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(240px, 1fr));
  gap: 14px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.notebooks-home__grid-item {
  display: grid;
  min-width: 0;
}

/* 占位卡：虚线边框 + 加号，尺寸跟随网格单元，与真实卡片同宽同高 */
.notebooks-home__placeholder {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 6px;
  width: 100%;
  height: 100%;
  /* 与真实卡片的内容高度相当，保证同一行的两张卡等高 */
  min-height: 80px;
  padding: 16px;
  border: 1px dashed var(--color-border);
  border-radius: var(--radius-md);
  background-color: transparent;
  color: var(--color-text-muted);
  transition:
    border-color 0.15s ease,
    background-color 0.15s ease,
    color 0.15s ease;
}

.notebooks-home__placeholder:hover {
  border-color: var(--color-accent);
  background-color: var(--color-accent-soft);
  color: var(--color-text);
}

.notebooks-home__placeholder-plus {
  font-size: 20px;
  font-weight: 300;
  line-height: 1;
}

.notebooks-home__placeholder-label {
  font-size: var(--font-size-ui);
}

@media (max-width: 640px) {
  .notebooks-home__header {
    height: auto;
    padding: 10px 12px;
    flex-wrap: wrap;
    gap: 8px;
  }

  .notebooks-home__subtitle {
    display: none;
  }

  .notebooks-home__main {
    padding: 12px;
  }

  .notebooks-home__grid {
    grid-template-columns: minmax(0, 1fr);
    gap: 10px;
  }

  .notebooks-home__empty {
    margin-top: 24px;
    padding: 24px 16px;
  }
}

/* 触屏才放大命中区域：桌面保持现在的视觉尺寸（header 56px 高，44px 按钮正好放得下） */
@media (pointer: coarse) {
  .notebooks-home__primary,
  .notebooks-home__account,
  .notebooks-home__logout,
  .notebooks-home__create-submit,
  .notebooks-home__create-cancel {
    min-width: 44px;
    min-height: 44px;
    padding: 0 14px;
  }

  .notebooks-home__create-input {
    min-height: 44px;
  }
}
</style>
