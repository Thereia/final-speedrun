<script setup lang="ts">
import { computed, ref } from 'vue'
import { useDocumentsStore } from '../../stores/documents'
import EmptyState from './EmptyState.vue'

const emit = defineEmits<{ upload: [] }>()

const CATEGORY_OPTIONS = ['全部', '课件', '试卷', '作业'] as const

const documentsStore = useDocumentsStore()
const filterCategory = ref<string>('全部')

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

    <p v-if="documentsStore.isLoading" class="doc-list__status">加载中...</p>

    <div v-else-if="loadError" class="doc-list__status doc-list__status--error" role="alert">
      {{ loadError }}
    </div>

    <EmptyState v-else-if="documentsStore.documents.length === 0" @upload="emit('upload')" />

    <ul v-else class="doc-list__items">
      <li v-for="doc in documentsStore.documents" :key="doc.document_id" class="doc-list__item">
        <label class="doc-row">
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
  gap: 8px;
  padding: 8px 12px;
  cursor: pointer;
  transition: background-color 0.12s ease;
}

.doc-row:hover {
  background-color: var(--color-surface-3);
}

.doc-row input[type='checkbox'] {
  margin-top: 3px;
  accent-color: var(--color-accent);
  flex: none;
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
