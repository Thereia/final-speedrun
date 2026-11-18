<script setup lang="ts">
import { ref } from 'vue'
import type { NotebookSummary } from '../api/notebooks'

const props = defineProps<{ notebook: NotebookSummary }>()

const emit = defineEmits<{
  open: [notebookId: string]
  rename: [notebookId: string, title: string]
  delete: [notebookId: string, title: string]
}>()

const menuRef = ref<HTMLDetailsElement | null>(null)

/** 点完菜单项收起下拉，避免下次进入页面还开着 */
function closeMenu(): void {
  menuRef.value?.removeAttribute('open')
}

function onRename(): void {
  closeMenu()
  emit('rename', props.notebook.notebook_id, props.notebook.title)
}

function onDelete(): void {
  closeMenu()
  emit('delete', props.notebook.notebook_id, props.notebook.title)
}

/** 创建时间只显示到天；解析失败时给出占位而不是 Invalid Date */
function formatCreatedAt(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) {
    return '未知时间'
  }
  const month = String(date.getMonth() + 1).padStart(2, '0')
  const day = String(date.getDate()).padStart(2, '0')
  return `${date.getFullYear()}-${month}-${day}`
}
</script>

<template>
  <article class="notebook-card">
    <button
      type="button"
      class="notebook-card__open"
      :aria-label="`打开笔记本 ${props.notebook.title}`"
      @click="emit('open', props.notebook.notebook_id)"
    >
      <h3 class="notebook-card__title" :title="props.notebook.title">
        {{ props.notebook.title }}
      </h3>
      <p class="notebook-card__meta">
        <span class="notebook-card__date">{{ formatCreatedAt(props.notebook.created_at) }}</span>
        <span class="notebook-card__sources">{{ props.notebook.file_count }} 个来源</span>
      </p>
    </button>

    <details ref="menuRef" class="notebook-card__menu">
      <summary class="notebook-card__menu-trigger" aria-label="笔记本操作">⋯</summary>
      <div class="notebook-card__actions" role="menu">
        <button type="button" role="menuitem" class="notebook-card__action" @click="onRename">
          重命名
        </button>
        <button
          type="button"
          role="menuitem"
          class="notebook-card__action notebook-card__action--danger"
          @click="onDelete"
        >
          删除
        </button>
      </div>
    </details>
  </article>
</template>

<style scoped>
.notebook-card {
  position: relative;
  min-width: 0;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background-color: var(--color-surface);
  transition:
    border-color 0.15s ease,
    background-color 0.15s ease;
}

.notebook-card:hover {
  border-color: rgba(79, 156, 249, 0.55);
  background-color: var(--color-surface-2);
}

.notebook-card__open {
  display: flex;
  flex-direction: column;
  gap: 10px;
  width: 100%;
  min-width: 0;
  padding: 16px 16px 14px;
  border: none;
  background: transparent;
  text-align: left;
}

.notebook-card__title {
  margin: 0;
  padding-right: 28px;
  overflow: hidden;
  color: var(--color-text);
  font-size: var(--font-size-title);
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.notebook-card__meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  margin: 0;
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
}

.notebook-card__sources {
  padding: 1px 8px;
  border-radius: 999px;
  background-color: var(--color-surface-3);
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
}

.notebook-card__menu {
  position: absolute;
  top: 10px;
  right: 10px;
}

.notebook-card__menu-trigger {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  border-radius: var(--radius-sm);
  color: var(--color-text-muted);
  cursor: pointer;
  list-style: none;
  user-select: none;
}

.notebook-card__menu-trigger::-webkit-details-marker {
  display: none;
}

.notebook-card__menu-trigger:hover,
.notebook-card__menu[open] .notebook-card__menu-trigger {
  background-color: var(--color-surface-3);
  color: var(--color-text);
}

.notebook-card__actions {
  position: absolute;
  top: 30px;
  right: 0;
  z-index: 5;
  display: flex;
  flex-direction: column;
  min-width: 96px;
  padding: 4px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: var(--color-surface-2);
  box-shadow: 0 8px 20px rgba(0, 0, 0, 0.35);
}

.notebook-card__action {
  padding: 6px 10px;
  border: none;
  border-radius: 4px;
  background: transparent;
  color: var(--color-text);
  font-size: var(--font-size-ui);
  text-align: left;
}

.notebook-card__action:hover {
  background-color: var(--color-surface-3);
}

.notebook-card__action--danger {
  color: var(--color-danger);
}

/* 触屏才放大：桌面保持 26px 的轻量触发器 */
@media (pointer: coarse) {
  .notebook-card__menu {
    top: 2px;
    right: 2px;
  }

  .notebook-card__menu-trigger {
    width: 44px;
    height: 44px;
  }

  /* 触发器变大后要给它让位，否则标题会压在「⋯」下面 */
  .notebook-card__title {
    padding-right: 44px;
  }

  .notebook-card__actions {
    top: 46px;
  }

  .notebook-card__action {
    min-height: 44px;
    padding: 0 12px;
  }
}
</style>
