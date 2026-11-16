<script setup lang="ts">
const emit = defineEmits<{ upload: [] }>()
</script>

<template>
  <button type="button" class="empty-state" @click="emit('upload')">
    <span class="empty-state__icon" aria-hidden="true">📂</span>
    <span class="empty-state__title">还没有上传文档</span>
    <span class="empty-state__hint">点击上传 PDF / DOCX 课件、试卷或作业</span>
  </button>
</template>

<style scoped>
.empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  width: 100%;
  padding: 28px 16px;
  border: 1px dashed var(--color-border);
  border-radius: var(--radius-md);
  background: transparent;
  color: var(--color-text-muted);
  text-align: center;
  transition:
    border-color 0.15s ease,
    background-color 0.15s ease;
}

.empty-state:hover {
  border-color: var(--color-accent);
  background-color: var(--color-accent-soft);
}

.empty-state__icon {
  font-size: 28px;
  line-height: 1;
}

.empty-state__title {
  font-size: 14px;
  color: var(--color-text);
}

.empty-state__hint {
  font-size: 12px;
}
</style>
