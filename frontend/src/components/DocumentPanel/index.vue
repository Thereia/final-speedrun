<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useDocumentsStore } from '../../stores/documents'
import DocumentList from './DocumentList.vue'
import UploadZone from './UploadZone.vue'

const documentsStore = useDocumentsStore()
const uploadZoneRef = ref<InstanceType<typeof UploadZone> | null>(null)

/** 空状态里的上传引导 → 打开 UploadZone 的文件选择框 */
function openFilePicker(): void {
  uploadZoneRef.value?.openFilePicker()
}

onMounted(() => {
  void documentsStore.fetchDocuments()
})
</script>

<template>
  <section class="doc-panel" aria-label="文档管理">
    <header class="doc-panel__header">
      <h2 class="doc-panel__title">我的文档</h2>
      <span class="doc-panel__count">{{ documentsStore.documents.length }} 篇</span>
    </header>

    <UploadZone ref="uploadZoneRef" />
    <DocumentList @upload="openFilePicker" />
  </section>
</template>

<style scoped>
.doc-panel {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  background-color: var(--color-surface);
}

.doc-panel__header {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  padding: 12px 12px 10px;
  border-bottom: 1px solid var(--color-border);
}

.doc-panel__title {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.3px;
  color: var(--color-text);
}

.doc-panel__count {
  font-size: 11px;
  color: var(--color-text-muted);
}
</style>
