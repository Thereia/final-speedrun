<script setup lang="ts">
import { computed, ref } from 'vue'
import { useDocumentsStore } from '../../stores/documents'
import EmptyState from './EmptyState.vue'

const emit = defineEmits<{ upload: [] }>()

const CATEGORY_OPTIONS = ['全部', '课件', '试卷', '作业'] as const

const documentsStore = useDocumentsStore()
const filterCategory = ref<string>('全部')
/** 删除失败的可见提示（与列表加载错误分开，避免被 EmptyState 逻辑吞掉） */
const actionError = ref<string | null>(null)

const allSelected = computed<boolean>(
  () =>
    documentsStore.documents.length > 0 &&
    documentsStore.selectedIds.size === documentsStore.documents.length,
)

const partiallySelected = computed<boolean>(
  () => documentsStore.selectedIds.size > 0 && !allSelected.value,
)

/** 列表为空且加载失败时，用错误提示替代空状态，避免误以为「还没上传」 */
const loadError = computed<string | null>(() =>
  documentsStore.documents.length === 0 ? documentsStore.errorMessage : null,
)

function onFilterChange(): void {
  actionError.value = null
  const category = filterCategory.value === '全部' ? undefined : filterCategory.value
  void documentsStore.fetchDocuments(category)
}

function onToggleAll(): void {
  if (allSelected.value) {
    documentsStore.clearSelection()
  } else {
    documentsStore.selectAll()
  }
}

function categoryLabel(category: string | null): string {
  return category ?? '未分类'
}

/** 删除单篇文档：二次确认后才发请求，失败给出可见提示 */
async function onDelete(documentId: string, title: string): Promise<void> {
  if (documentsStore.deletingId) {
    return
  }
  const confirmed = window.confirm(
    `确定删除「${title}」吗？该文档的切片与向量索引会一并删除，且不可恢复。`,
  )
  if (!confirmed) {
    return
  }

  actionError.value = null
  const ok = await documentsStore.deleteDocument(documentId)
  if (!ok) {
    actionError.value = documentsStore.errorMessage ?? '删除失败，请稍后重试'
  }
}
</script>

<template>
  <div class="doc-list">
    <div class="doc-list__toolbar">
      <label class="doc-list__select-all">
        <input
          type="checkbox"
          :checked="allSelected"
          :indeterminate="partiallySelected"
          :disabled="documentsStore.documents.length === 0"
          @change="onToggleAll"
        />
        <span>全选</span>
      </label>

      <label class="doc-list__filter">
        <span>类别</span>
        <select v-model="filterCategory" @change="onFilterChange">
          <option v-for="item in CATEGORY_OPTIONS" :key="item" :value="item">{{ item }}</option>
        </select>
      </label>
    </div>

    <p v-if="actionError" class="doc-list__status doc-list__status--error" role="alert">
      {{ actionError }}
    </p>

    <p v-if="documentsStore.isLoading" class="doc-list__status">加载中...</p>

    <div v-else-if="loadError" class="doc-list__status doc-list__status--error" role="alert">
      {{ loadError }}
    </div>

    <EmptyState v-else-if="documentsStore.documents.length === 0" @upload="emit('upload')" />

    <ul v-else class="doc-list__items">
      <li v-for="doc in documentsStore.documents" :key="doc.document_id" class="doc-list__item">
        <div class="doc-row">
          <label class="doc-row__main">
            <input
              type="checkbox"
              :checked="documentsStore.isSelected(doc.document_id)"
              @change="documentsStore.toggleSelect(doc.document_id)"
            />

            <span class="doc-row__type" :class="`doc-row__type--${doc.doc_type}`" aria-hidden="true">
              {{ doc.doc_type.toUpperCase() }}
            </span>

            <span class="doc-row__body">
              <span class="doc-row__title" :title="doc.title">{{ doc.title }}</span>
              <span class="doc-row__meta">
                <span class="doc-row__category">{{ categoryLabel(doc.category) }}</span>
                <span class="doc-row__chunks">{{ doc.chunk_count }} 切片</span>
              </span>
            </span>
          </label>

          <button
            type="button"
            class="doc-row__delete"
            :class="{ 'doc-row__delete--busy': documentsStore.deletingId === doc.document_id }"
            :disabled="documentsStore.deletingId !== null"
            :aria-label="`删除 ${doc.title}`"
            :title="`删除 ${doc.title}`"
            @click="onDelete(doc.document_id, doc.title)"
          >
            {{ documentsStore.deletingId === doc.document_id ? '删除中…' : '删除' }}
          </button>
        </div>
      </li>
    </ul>
  </div>
</template>

<style scoped>
.doc-list {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-height: 0;
}

.doc-list__toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 12px;
  border-bottom: 1px solid var(--color-border);
  font-size: 12px;
  color: var(--color-text-muted);
}

.doc-list__select-all,
.doc-list__filter {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.doc-list__select-all input {
  accent-color: var(--color-accent);
}

.doc-list__filter select {
  padding: 3px 6px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: var(--color-surface-2);
  font-size: 12px;
}

.doc-list__status {
  margin: 0;
  padding: 16px 12px;
  font-size: 12px;
  color: var(--color-text-muted);
}

.doc-list__status--error {
  color: var(--color-danger);
}

.doc-list__items {
  flex: 1;
  margin: 0;
  padding: 4px 0;
  overflow-y: auto;
  list-style: none;
}

.doc-list__item {
  border-bottom: 1px solid transparent;
}

.doc-row {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  padding: 8px 8px 8px 12px;
  transition: background-color 0.12s ease;
}

.doc-row:hover {
  background-color: var(--color-surface-3);
}

.doc-row__main {
  display: flex;
  flex: 1;
  align-items: flex-start;
  gap: 8px;
  min-width: 0;
  cursor: pointer;
}

.doc-row__main input[type='checkbox'] {
  margin-top: 3px;
  accent-color: var(--color-accent);
  flex: none;
}

/* 删除按钮常驻但低调：悬停/键盘聚焦时提亮，触屏设备也点得到 */
.doc-row__delete {
  flex: none;
  align-self: center;
  padding: 3px 8px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--color-text-muted);
  font-size: 11.5px;
  line-height: 1.4;
  opacity: 0.65;
  transition:
    opacity 0.12s ease,
    color 0.12s ease,
    border-color 0.12s ease,
    background-color 0.12s ease;
}

.doc-row:hover .doc-row__delete,
.doc-row__delete:focus-visible,
.doc-row__delete--busy {
  opacity: 1;
}

.doc-row__delete:hover:not(:disabled) {
  color: var(--color-danger);
  border-color: rgba(248, 113, 113, 0.45);
  background-color: rgba(248, 113, 113, 0.1);
}

.doc-row__delete:disabled {
  cursor: not-allowed;
  opacity: 0.5;
}

.doc-row__type {
  flex: none;
  margin-top: 1px;
  padding: 1px 5px;
  border-radius: 4px;
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 0.5px;
  line-height: 1.5;
}

.doc-row__type--pdf {
  color: #ffb4a2;
  background-color: rgba(239, 108, 88, 0.18);
}

.doc-row__type--docx {
  color: #9ec5ff;
  background-color: rgba(79, 156, 249, 0.18);
}

.doc-row__body {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.doc-row__title {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
  color: var(--color-text);
}

.doc-row__meta {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 11px;
  color: var(--color-text-muted);
}

.doc-row__category {
  padding: 0 6px;
  border-radius: 999px;
  background-color: var(--color-surface-2);
}
</style>
