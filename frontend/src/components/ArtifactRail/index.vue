<script setup lang="ts">
/**
 * 左栏「产物」区：题目集、视频脚本这类产出物，和笔记本（对话）解耦。
 *
 * 本轮只做占位入口：数据是写死的三条，不可点击、不进对话区。
 * 打开产物将来走独立页面 / 视图，接上产出管线后再把这里换成真实数据。
 */
interface ArtifactPlaceholder {
  id: string
  kind: 'question-set' | 'video-script'
  icon: string
  title: string
  meta: string
}

const artifacts: ArtifactPlaceholder[] = [
  {
    id: 'artifact-quiz-lab3',
    kind: 'question-set',
    icon: '题',
    title: '实验三自测 · 题目集',
    meta: '10 题 · 6 选择 / 4 简答 · 11-24',
  },
  {
    id: 'artifact-quiz-final',
    kind: 'question-set',
    icon: '题',
    title: '期末模拟 · 题目集',
    meta: '12 题 · 11-21',
  },
  {
    id: 'artifact-video-2pl',
    kind: 'video-script',
    icon: '视',
    title: '2PL 讲解 · 视频脚本',
    meta: '3 分 40 秒 · 脚本已生成',
  },
]
</script>

<template>
  <section class="artifact-rail" aria-label="产物（占位）">
    <header class="artifact-rail__head">
      <h2 class="artifact-rail__title">产物</h2>
    </header>

    <ul class="artifact-rail__items">
      <li
        v-for="artifact in artifacts"
        :key="artifact.id"
        class="artifact-rail__item"
        aria-disabled="true"
      >
        <span
          class="artifact-rail__icon"
          :class="`artifact-rail__icon--${artifact.kind === 'video-script' ? 'v' : 'q'}`"
          aria-hidden="true"
          >{{ artifact.icon }}</span
        >
        <span class="artifact-rail__body">
          <span class="artifact-rail__name">
            <span class="artifact-rail__name-text">{{ artifact.title }}</span>
            <span class="artifact-rail__tag">占位</span>
          </span>
          <span class="artifact-rail__meta">{{ artifact.meta }}</span>
        </span>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.artifact-rail {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  min-height: 0;
  overflow: auto;
}

.artifact-rail__head {
  display: flex;
  flex: none;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 13px 14px 7px;
}

.artifact-rail__title {
  margin: 0;
  color: var(--color-text-muted);
  font-size: 11.5px;
  font-weight: 600;
  letter-spacing: 0.09em;
  text-transform: uppercase;
}

.artifact-rail__items {
  margin: 0;
  padding: 0 8px 8px;
  list-style: none;
}

/* 占位项没有可点的动作：不给 hover 底色，光标也保持默认 */
.artifact-rail__item {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  padding: 8px 10px;
  border-radius: 8px;
  cursor: default;
}

.artifact-rail__icon {
  display: grid;
  flex: 0 0 24px;
  width: 24px;
  height: 24px;
  margin-top: 1px;
  place-items: center;
  border-radius: 6px;
  font-size: 11px;
  font-weight: 700;
}

.artifact-rail__icon--q {
  background-color: var(--color-accent-soft);
  color: var(--color-link);
}

.artifact-rail__icon--v {
  background-color: var(--color-warning-soft);
  color: var(--color-warning);
}

.artifact-rail__body {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
}

.artifact-rail__name {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.artifact-rail__name-text {
  overflow: hidden;
  color: var(--color-text);
  font-size: 12.5px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.artifact-rail__tag {
  flex: none;
  padding: 0 5px;
  border: 1px solid var(--color-border);
  border-radius: 4px;
  color: var(--color-text-muted);
  font-size: 11px;
  line-height: 1.55;
}

.artifact-rail__meta {
  overflow: hidden;
  color: var(--color-text-faint);
  font-size: 11px;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
