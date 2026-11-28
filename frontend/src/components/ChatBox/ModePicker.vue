<script setup lang="ts">
import { computed, ref } from 'vue'
import { useNotebooksStore } from '../../stores/notebooks'
import type { LearningPath } from '../../types'

interface ModeOption {
  value: LearningPath
  icon: string
  label: string
  hint: string
}

/** 与后端 learning_path 枚举一致：C 日常理解 / A 深度理解 / B 考试专注 */
// 三条 hint 是用户看到的说明，必须与 `agent/nodes.py` 真正注入的指令一致
// （B 原来写「答案要点必须指回页码」，而 S5 之后试卷不再按页出题、引用改成章节或题号）
const options: ModeOption[] = [
  { value: 'C', icon: '日', label: '日常理解', hint: '直接回答，可用常识与网络' },
  { value: 'A', icon: '深', label: '深度理解', hint: '先直觉或类比，再讲原理与推导，最后说适用条件' },
  { value: 'B', icon: '考', label: '考试专注', hint: '先给可作答的结论或要点（分点），再列易错点与记忆点' },
]

const notebooksStore = useNotebooksStore()
const open = ref(false)

const current = computed<ModeOption>(
  () => options.find((option) => option.value === notebooksStore.learningPath) ?? options[0],
)

function select(path: LearningPath): void {
  notebooksStore.setLearningPath(path)
  open.value = false
}

function toggle(): void {
  open.value = !open.value
}
</script>

<template>
  <div class="mode-picker">
    <button
      type="button"
      class="mode-picker__trigger"
      :aria-expanded="open"
      aria-label="回答模式"
      @click="toggle"
    >
      <span class="mode-picker__icon" aria-hidden="true">{{ current.icon }}</span>
      {{ current.label }}
      <span class="mode-picker__caret" aria-hidden="true">▴</span>
    </button>

    <template v-if="open">
      <div class="mode-picker__backdrop" @click="open = false" />
      <div class="mode-picker__menu" role="menu">
        <p class="mode-picker__title">回答模式（只影响后续轮）</p>
        <button
          v-for="option in options"
          :key="option.value"
          type="button"
          class="mode-picker__item"
          :class="{ 'mode-picker__item--active': option.value === notebooksStore.learningPath }"
          role="menuitem"
          @click="select(option.value)"
        >
          <span class="mode-picker__item-label">{{ option.label }}</span>
          <span class="mode-picker__item-hint">{{ option.hint }}</span>
        </button>
      </div>
    </template>
  </div>
</template>

<style scoped>
.mode-picker {
  position: relative;
}

.mode-picker__trigger {
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 4px 9px;
  border: 1px solid var(--color-border);
  border-radius: 7px;
  background-color: var(--color-surface-2);
  color: var(--color-text);
  font-size: 12.5px;
}

.mode-picker__trigger:hover {
  border-color: var(--color-accent);
}

.mode-picker__icon {
  display: grid;
  width: 14px;
  height: 14px;
  place-items: center;
  border-radius: 4px;
  background-color: var(--color-accent-soft);
  color: var(--color-link);
  font-size: 9px;
}

.mode-picker__caret {
  color: var(--color-text-muted);
  font-size: 10px;
}

.mode-picker__backdrop {
  position: fixed;
  inset: 0;
  z-index: 20;
}

.mode-picker__menu {
  position: absolute;
  right: 0;
  bottom: calc(100% + 8px);
  z-index: 30;
  min-width: 280px;
  padding: 6px;
  border: 1px solid var(--color-border);
  border-radius: 10px;
  background-color: var(--color-surface);
  box-shadow: var(--shadow-pop);
}

.mode-picker__title {
  margin: 0;
  padding: 4px 9px 6px;
  color: var(--color-text-muted);
  font-size: 11px;
}

.mode-picker__item {
  display: flex;
  flex-direction: column;
  gap: 1px;
  width: 100%;
  padding: 7px 9px;
  border-radius: 7px;
  text-align: left;
}

.mode-picker__item:hover,
.mode-picker__item--active {
  background-color: var(--color-surface-2);
}

.mode-picker__item-label {
  font-size: 13px;
}

.mode-picker__item-hint {
  color: var(--color-text-muted);
  font-size: 11.5px;
  line-height: 1.45;
}
</style>
