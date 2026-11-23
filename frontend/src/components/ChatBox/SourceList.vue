<script setup lang="ts">
import type { ChatSource } from '../../types'

/**
 * 摘要截断长度：够看出这段讲什么，又不至于把整段切片塞进对话流。
 * 卡片本身只显示一行（CSS 再兜一次省略号），这个长度决定截到哪儿。
 */
const EXCERPT_LENGTH = 80

/**
 * 文案只说「检索到的相关片段」，不说「参考来源」：
 * sources 只是检索命中的候选片段，最终回答由模型基于工具输出生成，未必真的读了它们。
 * 叫「参考来源」会让人以为答案引用了这些内容，与事实不符。
 */
const props = defineProps<{ sources: ChatSource[] }>()
const emit = defineEmits<{ open: [source: ChatSource] }>()

/** 有证据编号就用编号（与正文 [n] 对得上），旧消息退回列表下标 */
function displayNumber(source: ChatSource, index: number): number {
  return source.number ?? index + 1
}

/** 相似度转百分比；后端异常值兜底成占位符而不是 NaN% */
function scoreText(score: number): string {
  return Number.isFinite(score) ? `${(score * 100).toFixed(1)}%` : '—'
}

/** 相似度只是一个数字时没人知道它什么意思，统一挂在 title / aria-label 上 */
function scoreHint(score: number): string {
  return `相似度 ${scoreText(score)}（0–100%，越高越相关）`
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
        <!-- 截断的片段整行都可展开看原文；短片段没有可展开的内容，就只给一行 -->
        <details v-if="isTruncated(source.content)" class="source__details">
          <summary class="source__row" @click="emit('open', source)">
            <span class="source__index" :title="`文档内第 ${source.chunk_index + 1} 片`">
              {{ displayNumber(source, index) }}
            </span>
            <span class="source__title" :title="source.doc_title">
              {{ source.doc_title || '未命名文档' }}
            </span>
            <span
              class="source__score"
              :title="scoreHint(source.score)"
              :aria-label="scoreHint(source.score)"
            >
              {{ scoreText(source.score) }}
            </span>
            <span class="source__chevron" aria-hidden="true">▸</span>
            <span class="source__excerpt">{{ excerpt(source.content) }}</span>
          </summary>
          <p class="source__content">{{ source.content }}</p>
        </details>

        <div v-else class="source__row" @click="emit('open', source)">
          <span class="source__index" :title="`文档内第 ${source.chunk_index + 1} 片`">
            {{ displayNumber(source, index) }}
          </span>
          <span class="source__title" :title="source.doc_title">
            {{ source.doc_title || '未命名文档' }}
          </span>
          <span
            class="source__score"
            :title="scoreHint(source.score)"
            :aria-label="scoreHint(source.score)"
          >
            {{ scoreText(source.score) }}
          </span>
          <span class="source__excerpt">{{ excerpt(source.content) }}</span>
        </div>
      </li>
    </ul>
  </details>
</template>

<style scoped>
.sources {
  /* 消息列是 align-items: flex-start，不加宽度约束会被摘要的最大内容宽度撑开 */
  width: 100%;
  max-width: 100%;
  margin-top: 2px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: var(--color-surface-2);
  font-size: var(--font-size-aux);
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
  padding: 0 10px 6px;
  list-style: none;
}

.source + .source {
  border-top: 1px dashed var(--color-border);
}

/* 每项两行：序号 + 文件名 + 相似度 / 一行截断的摘要；不再逐项重复「第 N 片」「展开原文」 */
.source__row {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 2px 8px;
  padding: 6px 0;
}

.source__details > summary.source__row {
  cursor: pointer;
  list-style: none;
  user-select: none;
}

.source__details > summary.source__row::-webkit-details-marker {
  display: none;
}

.source__index {
  flex: none;
  min-width: 12px;
  color: var(--color-text-muted);
  font-variant-numeric: tabular-nums;
  text-align: right;
}

.source__title {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  color: var(--color-text);
  font-size: var(--font-size-aux);
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 相似度只留数字，「相似度」三个字放进 title / aria-label，不再每项重复一遍 */
.source__score {
  flex: none;
  color: var(--color-text-muted);
  font-variant-numeric: tabular-nums;
  opacity: 0.85;
}

.source__chevron {
  flex: none;
  color: var(--color-accent);
  font-size: 10px;
  line-height: 1;
  transition: transform 0.15s ease;
}

.source__details[open] .source__chevron {
  transform: rotate(90deg);
}

.source__excerpt {
  flex: 0 0 100%;
  min-width: 0;
  overflow: hidden;
  color: var(--color-text-muted);
  line-height: 1.6;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.source__content {
  margin: 0 0 6px;
  padding: 6px 8px;
  border-left: 2px solid var(--color-accent);
  background-color: var(--color-bg);
  color: var(--color-text-muted);
  line-height: 1.65;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}

/* 触屏才放大：折叠标题撑到 44px。这里不用负 margin 偷高度，
   否则下半截会被下面的列表盖住，看着有 44 实际点不到 */
@media (pointer: coarse) {
  .sources__summary {
    padding: 13px 10px;
  }
}
</style>
