<script setup lang="ts">
import type { ChatSource } from '../../types'

/** 摘要截断长度：够看出这段讲什么，又不至于把整段切片塞进对话流 */
const EXCERPT_LENGTH = 80

/**
 * 文案只说「检索到的相关片段」，不说「参考来源」：
 * sources 只是检索命中的候选片段，最终回答由模型基于工具输出生成，未必真的读了它们。
 * 叫「参考来源」会让人以为答案引用了这些内容，与事实不符。
 */
const props = defineProps<{ sources: ChatSource[] }>()

/** 相似度转百分比；后端异常值兜底成占位符而不是 NaN% */
function scoreText(score: number): string {
  return Number.isFinite(score) ? `${(score * 100).toFixed(1)}%` : '—'
}

function excerpt(text: string): string {
  const trimmed = text.trim()
  return trimmed.length > EXCERPT_LENGTH ? `${trimmed.slice(0, EXCERPT_LENGTH)}…` : trimmed
}

function isTruncated(text: string): boolean {
  return text.trim().length > EXCERPT_LENGTH
}
</script>

<template>
  <details v-if="props.sources.length > 0" class="sources">
    <summary class="sources__summary">检索到的相关片段（{{ props.sources.length }}）</summary>

    <ul class="sources__list">
      <li
        v-for="(source, index) in props.sources"
        :key="`${source.doc_title}-${source.chunk_index}-${index}`"
        class="source"
      >
        <div class="source__head">
          <span class="source__title" :title="source.doc_title">
            {{ source.doc_title || '未命名文档' }}
          </span>
          <span class="source__meta">
            第 {{ source.chunk_index + 1 }} 片 · 相似度 {{ scoreText(source.score) }}
          </span>
        </div>

        <p class="source__excerpt">{{ excerpt(source.content) }}</p>

        <details v-if="isTruncated(source.content)" class="source__full">
          <summary>展开原文</summary>
          <p class="source__content">{{ source.content }}</p>
        </details>
      </li>
    </ul>
  </details>
</template>

<style scoped>
.sources {
  margin-top: 2px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: var(--color-surface-2);
  font-size: 12px;
}

.sources__summary {
  padding: 5px 10px;
  color: var(--color-text-muted);
  cursor: pointer;
  user-select: none;
}

.sources__summary:hover {
  color: var(--color-text);
}

.sources__list {
  margin: 0;
  padding: 0 10px 8px;
  list-style: none;
}

.source {
  padding: 6px 0;
  border-top: 1px dashed var(--color-border);
}

.source__head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
}

.source__title {
  overflow: hidden;
  color: var(--color-text);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.source__meta {
  flex: none;
  color: var(--color-text-muted);
  font-size: 11px;
}

.source__excerpt {
  margin: 4px 0 0;
  color: var(--color-text-muted);
  line-height: 1.55;
  overflow-wrap: anywhere;
}

.source__full {
  margin-top: 4px;
}

.source__full summary {
  color: var(--color-accent);
  font-size: 11px;
  cursor: pointer;
  user-select: none;
}

.source__content {
  margin: 4px 0 0;
  padding: 6px 8px;
  border-left: 2px solid var(--color-accent);
  background-color: var(--color-bg);
  color: var(--color-text-muted);
  line-height: 1.6;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}

/* 触屏才放大：折叠标题用 padding + 负 margin 撑命中区，列表密度不变 */
@media (pointer: coarse) {
  .sources__summary {
    padding: 13px 10px;
    margin: -8px 0;
  }
}
</style>
