<script setup lang="ts">
import { computed, ref } from 'vue'
import { useNotebooksStore } from '../../stores/notebooks'

/**
 * 「只在这些资料里检索」的资料选择器（输入框左侧那一栏）。
 *
 * 只列**课件**：试卷/作业不切块、不参与向量检索，列进来就是骗人。
 * 勾选状态就是这一轮提交的 `file_ids`（见 store 的 requestFileIds）：
 * 全选与一份都不勾都不传，等于「全部已启用资料」——与后端契约同一份语义，
 * 所以按钮上写「全部」而不是「0 份」，别让界面说的和实际查的不一致。
 */
const notebooksStore = useNotebooksStore()
const open = ref(false)

const total = computed<number>(() => notebooksStore.scopeCandidates.length)
const selected = computed<string[]>(() => notebooksStore.scopedFileIds)

const label = computed<string>(() => {
  if (total.value === 0) {
    return '范围：还没有课件'
  }
  if (selected.value.length === 0 || selected.value.length === total.value) {
    return `范围：全部 ${total.value} 份课件`
  }
  return `范围：已选 ${selected.value.length}/${total.value} 份课件`
})

function isSelected(fileId: string): boolean {
  return selected.value.includes(fileId)
}

function toggle(fileId: string, event: Event): void {
  notebooksStore.toggleScopedFile(fileId, (event.target as HTMLInputElement).checked)
}

function selectAll(): void {
  notebooksStore.selectAllScopedFiles()
}

function selectNone(): void {
  notebooksStore.selectNoScopedFiles()
}

function toggleOpen(): void {
  open.value = !open.value
}
</script>

<template>
  <div class="file-scope">
    <button
      type="button"
      class="file-scope__trigger"
      :aria-expanded="open"
      aria-label="检索范围"
      @click="toggleOpen"
    >
      <span class="file-scope__lock" aria-hidden="true" />
      {{ label }}
      <span class="file-scope__caret" aria-hidden="true">▴</span>
    </button>

    <template v-if="open">
      <div class="file-scope__backdrop" @click="open = false" />
      <div class="file-scope__menu" role="group" aria-label="选择检索范围">
        <p class="file-scope__title">只在这些资料里检索（只影响后续轮）</p>

        <ul v-if="total > 0" class="file-scope__list">
          <li v-for="file in notebooksStore.scopeCandidates" :key="file.file_id">
            <label class="file-scope__item">
              <input
                type="checkbox"
                class="file-scope__input"
                :data-file-id="file.file_id"
                :checked="isSelected(file.file_id)"
                @change="toggle(file.file_id, $event)"
              />
              <span class="file-scope__item-title">{{ file.title }}</span>
            </label>
          </li>
        </ul>
        <p v-else class="file-scope__note">这个笔记本还没有课件资料</p>

        <div class="file-scope__actions">
          <button
            type="button"
            class="file-scope__action"
            data-scope="all"
            @click="selectAll"
          >
            全选
          </button>
          <button
            type="button"
            class="file-scope__action"
            data-scope="none"
            @click="selectNone"
          >
            全不选
          </button>
        </div>
        <p class="file-scope__note">默认全选；一份都不勾等于按全部课件检索。试卷不参与检索，不在此列。</p>
      </div>
    </template>
  </div>
</template>

<style scoped>
.file-scope {
  position: relative;
  min-width: 0;
}

.file-scope__trigger {
  display: flex;
  align-items: center;
  gap: 6px;
  max-width: 100%;
  padding: 4px 9px;
  border: 1px solid transparent;
  border-radius: 7px;
  background: transparent;
  color: var(--color-text-muted);
  font-size: 11.5px;
  white-space: nowrap;
}

.file-scope__trigger:hover {
  border-color: var(--color-border);
  color: var(--color-text);
}

.file-scope__lock {
  position: relative;
  display: inline-block;
  flex: none;
  width: 12px;
  height: 12px;
  border: 1px solid currentColor;
  border-radius: 2px;
}

.file-scope__lock::after {
  position: absolute;
  top: 4px;
  right: 2px;
  left: 2px;
  height: 1px;
  background-color: currentColor;
  content: '';
}

.file-scope__caret {
  flex: none;
  font-size: 10px;
  opacity: 0.7;
}

.file-scope__backdrop {
  position: fixed;
  inset: 0;
  z-index: 20;
}

.file-scope__menu {
  position: absolute;
  bottom: calc(100% + 8px);
  left: 0;
  z-index: 30;
  width: min(320px, 70vw);
  padding: 6px;
  border: 1px solid var(--color-border);
  border-radius: 10px;
  background-color: var(--color-surface);
  box-shadow: var(--shadow-pop);
}

.file-scope__title {
  margin: 0;
  padding: 4px 9px 6px;
  color: var(--color-text-muted);
  font-size: 11px;
}

.file-scope__list {
  max-height: 220px;
  margin: 0;
  padding: 0;
  overflow-y: auto;
  list-style: none;
}

.file-scope__item {
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 6px 9px;
  border-radius: 7px;
  font-size: 13px;
}

.file-scope__item:hover {
  background-color: var(--color-surface-2);
}

.file-scope__input {
  flex: none;
  margin: 0;
}

.file-scope__item-title {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.file-scope__actions {
  display: flex;
  gap: 6px;
  padding: 6px 9px 4px;
}

.file-scope__action {
  padding: 3px 10px;
  border: 1px solid var(--color-border);
  border-radius: 6px;
  background-color: var(--color-surface-2);
  color: var(--color-text);
  font-size: 12px;
}

.file-scope__action:hover {
  border-color: var(--color-accent);
}

.file-scope__note {
  margin: 0;
  padding: 2px 9px 6px;
  color: var(--color-text-muted);
  font-size: 11px;
  line-height: 1.5;
}
</style>
