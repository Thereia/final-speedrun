<script setup lang="ts">
import { useChatStore } from '../../stores/chat'
import type { LearningPath } from '../../types'

interface PathOption {
  value: LearningPath
  icon: string
  label: string
}

/** C = 日常解释，A = 深度理解，B = 考试专注（与后端 learning_path 枚举一致） */
const options: PathOption[] = [
  { value: 'C', icon: '📖', label: '日常解释' },
  { value: 'A', icon: '🔬', label: '深度理解' },
  { value: 'B', icon: '🎯', label: '考试专注' },
]

const chatStore = useChatStore()

function select(path: LearningPath): void {
  chatStore.setLearningPath(path)
}
</script>

<template>
  <div class="path-toggle" role="group" aria-label="学习路径">
    <button
      v-for="option in options"
      :key="option.value"
      type="button"
      class="path-toggle__btn"
      :class="{ 'path-toggle__btn--active': chatStore.learningPath === option.value }"
      :aria-pressed="chatStore.learningPath === option.value"
      @click="select(option.value)"
    >
      <span class="path-toggle__icon" aria-hidden="true">{{ option.icon }}</span>
      <span class="path-toggle__label">{{ option.label }}</span>
    </button>
  </div>
</template>

<style scoped>
.path-toggle {
  display: inline-flex;
  gap: 4px;
  padding: 3px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background-color: var(--color-bg);
}

.path-toggle__btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 10px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--color-text-muted);
  font-size: var(--font-size-ui);
  transition:
    background-color 0.15s ease,
    color 0.15s ease,
    border-color 0.15s ease;
}

.path-toggle__btn:hover {
  color: var(--color-text);
  background-color: var(--color-surface-3);
}

.path-toggle__btn--active {
  color: var(--color-accent);
  background-color: var(--color-accent-soft);
  border-color: var(--color-accent);
}

.path-toggle__icon {
  font-size: 14px;
  line-height: 1;
}

@media (max-width: 767px) {
  .path-toggle__btn {
    padding: 6px 8px;
  }
}

/* 窄屏也保留文字标签：只留 emoji 用户认不出三条路径的区别，因此只压缩字号与间距 */
@media (max-width: 640px) {
  .path-toggle {
    gap: 2px;
    padding: 2px;
  }

  .path-toggle__btn {
    gap: 4px;
    padding: 5px 6px;
    font-size: var(--font-size-aux);
  }

  .path-toggle__icon {
    display: none;
  }
}

/* 触屏才放大命中区域：桌面保持现在的视觉尺寸。必须放在窄屏规则之后，否则被覆盖 */
@media (pointer: coarse) {
  .path-toggle__btn {
    min-width: 44px;
    min-height: 44px;
    padding: 0 12px;
  }
}
</style>
