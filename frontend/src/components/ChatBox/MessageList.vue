<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useNotebooksStore } from '../../stores/notebooks'
import { copyText } from '../../lib/clipboard'
import { renderMarkdown } from '../../lib/markdown'
import { usePreviewStore } from '../../stores/preview'
import type { ChatSource, Message } from '../../types'

const notebooksStore = useNotebooksStore()

const MODE_LABELS: Record<string, string> = {
  C: '日常理解',
  A: '深度理解',
  B: '考试专注',
}

const currentModeLabel = computed<string>(() => MODE_LABELS[notebooksStore.learningPath] ?? '')

function removedCount(message: Message): number {
  return message.invalidCitations?.length ?? 0
}
const listRef = ref<HTMLElement | null>(null)

/** 「已复制 / 复制失败」的提示停留时长 */
const COPY_FEEDBACK_MS = 1500

const copiedMessageId = ref<string | null>(null)
const failedMessageId = ref<string | null>(null)
let copyTimer: ReturnType<typeof setTimeout> | null = null

/** 打开一条来源对应的原文（PDF 定位到页；DOCX 直接打开文件）。 */
const preview = usePreviewStore()

function openSource(source: ChatSource): void {
  const notebookId = notebooksStore.currentNotebookId
  if (!notebookId) return
  // 旧消息可能没有 file_id：照样打开预览，由查看器说明「没有文件信息」，而不是静默无反应
  preview.open({
    notebookId,
    fileId: source.file_id ?? '',
    title: source.doc_title,
    page: source.page_number ?? null,
  })
}

/** 正文里的 [n] 点开：按编号找到本轮来源，再打开原文。 */
async function onAnswerClick(event: MouseEvent, message: Message): Promise<void> {
  const target = (event.target as HTMLElement | null)?.closest('a.citation')
  if (!target) return
  event.preventDefault()
  // 越界引用不跳转：它本来就不在本轮证据里
  if (target.hasAttribute('data-invalid')) return
  const number = Number(target.getAttribute('data-citation'))
  const sources = message.sources ?? []
  // 旧消息的 sources 没带 number，按编号顺序对应第 n 条
  const source =
    sources.find((item) => (item.number ?? 0) === number) ??
    (sources.every((item) => item.number == null) ? sources[number - 1] : undefined)
  if (source) await openSource(source)
}

/**
 * 本条消息允许被链接的引用编号。
 *
 * 新回答由后端下发编号；旧数据的 sources 可能没带 number，就按顺序 1..n 兜底。
 * 一条来源都没有时返回空数组：裸 [1] 只当普通文字，不制造死链。
 */
function knownCitations(message: Message): number[] {
  const sources = message.sources ?? []
  const numbers = sources
    .map((source) => source.number)
    .filter((number): number is number => typeof number === 'number')
  return numbers.length > 0 ? numbers : sources.map((_, index) => index + 1)
}

function clearCopyTimer(): void {
  if (copyTimer !== null) {
    clearTimeout(copyTimer)
    copyTimer = null
  }
}

/**
 * 复制一条回答。
 *
 * 必须复制消息的 markdown 正文（content），不能从 DOM 里抄 textContent——
 * 那样会把「知识点」「检索到的相关片段」这些界面标签一起带走。
 */
async function copyMessage(message: Message): Promise<void> {
  const ok = await copyText(message.content)
  clearCopyTimer()
  copiedMessageId.value = ok ? message.id : null
  failedMessageId.value = ok ? null : message.id
  copyTimer = setTimeout(() => {
    copiedMessageId.value = null
    failedMessageId.value = null
    copyTimer = null
  }, COPY_FEEDBACK_MS)
}

onUnmounted(clearCopyTimer)

/** 当天只给时分（14:07），跨天补上日期（11-17 14:07） */
function formatTime(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  const hh = String(d.getHours()).padStart(2, '0')
  const mm = String(d.getMinutes()).padStart(2, '0')
  const now = new Date()
  const sameDay =
    d.getFullYear() === now.getFullYear() &&
    d.getMonth() === now.getMonth() &&
    d.getDate() === now.getDate()
  if (sameDay) return `${hh}:${mm}`
  const M = String(d.getMonth() + 1).padStart(2, '0')
  const D = String(d.getDate()).padStart(2, '0')
  return `${M}-${D} ${hh}:${mm}`
}

/** 有阶段或工具才值得展开，避免空框 */
function hasTrace(message: { stages?: string[]; selected_tools?: string[] }): boolean {
  return Boolean(message.stages?.length || message.selected_tools?.length)
}

/** 是不是列表里最后一条消息：只有最后一条回答能「重新生成」 */
function isLastMessage(message: Message): boolean {
  return notebooksStore.messages[notebooksStore.messages.length - 1]?.id === message.id
}

/**
 * 回答下面那条操作行何时出现：
 * 复制要求有正文；重新生成只要求它是末尾那条（哪怕上一版是空回答也能重试）。
 */
function showsActions(message: Message): boolean {
  if (message.role !== 'assistant' || message.streaming) {
    return false
  }
  return message.content.trim().length > 0 || (isLastMessage(message) && notebooksStore.canRegenerate)
}

/** 重新生成末尾那条回答：清空同一条气泡重跑，不新增用户/助手气泡 */
function regenerate(): void {
  void notebooksStore.regenerate()
}

function traceSummary(message: { stages?: string[]; selected_tools?: string[] }): string {
  const parts: string[] = []
  if (message.stages?.length) parts.push(`${message.stages.length} 个阶段`)
  if (message.selected_tools?.length) parts.push(`${message.selected_tools.length} 个工具`)
  return parts.join(' · ')
}

function scrollToBottom(): void {
  void nextTick(() => {
    const el = listRef.value
    if (el) {
      el.scrollTop = el.scrollHeight
    }
  })
}

// token 追加时内容长度变化也要跟着滚，否则用户看不到最新一行
watch(
  () => [
    notebooksStore.messages.length,
    notebooksStore.isLoading,
    notebooksStore.messages[notebooksStore.messages.length - 1]?.content.length ?? 0,
  ],
  () => scrollToBottom(),
  { flush: 'post' },
)

onMounted(scrollToBottom)
</script>

<template>
  <div ref="listRef" class="message-list" role="log" aria-live="polite" aria-label="对话消息">
    <p
      v-if="
        notebooksStore.messages.length === 0 &&
        !notebooksStore.isLoading &&
        !notebooksStore.isLoadingHistory
      "
      class="message-list__empty"
    >
      直接提问即可：回答会基于本笔记本内的全部文件。
    </p>

    <article
      v-for="message in notebooksStore.messages"
      :key="message.id"
      class="msg"
      :class="`msg--${message.role}`"
    >
      <!-- 作者行照原型放在内容上方：用户「我 · 时间」，助手「Final Speedrun + 当前模式」 -->
      <div class="msg__who">
        <template v-if="message.role === 'assistant'">
          <b class="msg__who-name">Final Speedrun</b>
          <span class="msg__who-mode">{{ currentModeLabel }}</span>
        </template>
        <template v-else>
          我<template v-if="message.timestamp"> · {{ formatTime(message.timestamp) }}</template>
        </template>
      </div>

      <details
        v-if="message.role === 'assistant' && hasTrace(message)"
        class="msg__trace"
        :open="message.streaming || undefined"
      >
        <summary class="msg__trace-summary">
          本轮流程
          <span class="msg__trace-count">{{ traceSummary(message) }}</span>
        </summary>
        <div class="msg__trace-body">
          <ol v-if="message.stages?.length" class="msg__trace-stages">
            <li v-for="(stage, i) in message.stages" :key="`${message.id}-s${i}`">{{ stage }}</li>
          </ol>
          <!-- 空数组 / null 时整行不渲染：不写「工具：无」这种废话 -->
          <p v-if="message.selected_tools?.length" class="msg__trace-tools">
            工具：{{ message.selected_tools.join('、') }}
          </p>
        </div>
      </details>

      <!-- 流式期间显示「正在做什么」，而不是只留一个静止的气泡让用户以为卡住 -->
      <p v-if="message.role === 'assistant' && message.streaming" class="msg__live">
        {{ notebooksStore.stageLabel ? `正在${notebooksStore.stageLabel}…` : '正在生成…' }}
        <span v-if="notebooksStore.elapsedSeconds > 0">· 已等待 {{ notebooksStore.elapsedSeconds }} 秒</span>
      </p>

      <div class="msg__bubble">
        <div
          v-if="message.role === 'assistant'"
          class="md-body"
          v-html="renderMarkdown(message.content, message.invalidCitations, knownCitations(message))"
          @click="onAnswerClick($event, message)"
        />
        <p v-else class="msg__text">{{ message.content }}</p>
        <span
          v-if="message.streaming && message.content.length === 0"
          class="msg__caret"
          aria-hidden="true"
        />
      </div>


      <!-- 加标签：这些灰块原先没有任何说明，陌生用户会当成「参考来源」的延续 -->
      <div v-if="message.role === 'assistant' && message.knowledge_points?.length" class="msg__chips">
        <span class="msg__chips-label">知识点</span>
        <span v-for="point in message.knowledge_points" :key="point" class="chip">{{ point }}</span>
      </div>

      <div v-if="message.role === 'assistant'" class="msg__foot">
        <span v-if="isLastMessage(message)" class="msg__mode">{{ currentModeLabel }}</span>
        <time v-if="message.timestamp" class="msg__time" :datetime="message.timestamp">
          {{ formatTime(message.timestamp) }}
        </time>
        <span v-if="removedCount(message) > 0" class="msg__removed">
          <span class="msg__dot" aria-hidden="true" />
          本轮移除了 {{ removedCount(message) }} 处越界引用
        </span>
        <div v-if="showsActions(message)" class="msg__actions">
          <button
            v-if="message.content.trim()"
            type="button"
            class="msg__action msg__copy"
            aria-live="polite"
            :aria-label="copiedMessageId === message.id ? '已复制' : '复制这条回答'"
            @click="copyMessage(message)"
          >
            {{ copiedMessageId === message.id ? '已复制' : failedMessageId === message.id ? '复制失败' : '复制' }}
          </button>
          <button
            v-if="isLastMessage(message) && notebooksStore.canRegenerate"
            type="button"
            class="msg__action msg__regenerate"
            @click="regenerate"
          >
            重新生成
          </button>
        </div>
      </div>
    </article>
  </div>
</template>

<style scoped>
.message-list {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 24px;
  width: 100%;
  max-width: 760px;
  min-height: 0;
  margin: 0 auto;
  padding: 22px 24px 8px;
  overflow-y: auto;
}

.message-list__empty {
  margin: auto;
  font-size: 14.5px;
  line-height: 1.8;
  color: var(--color-text-muted);
}

.msg {
  display: flex;
  flex-direction: column;
  gap: 6px;
  width: 100%;
  max-width: 100%;
}

/* 原型里用户和助手都左对齐：用户内容靠左（气泡不贴右），助手正文占满内容宽度 */
.msg--user {
  align-self: flex-start;
  align-items: flex-start;
}

.msg--assistant {
  align-self: flex-start;
  align-items: flex-start;
}

.msg__who {
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--color-text-faint);
  font-size: 12px;
  line-height: 1.5;
}

.msg__who-name {
  color: var(--color-text-muted);
  font-weight: 600;
}

.msg__bubble {
  padding: 10px 12px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  font-size: 14.5px;
  line-height: 1.8;
  overflow-wrap: anywhere;
}

.msg--user .msg__bubble {
  display: inline-block;
  max-width: 92%;
  padding: 9px 13px;
  border-color: var(--color-border);
  background-color: var(--color-surface-2);
}

.msg--assistant .msg__bubble {
  align-self: stretch;
  padding: 0;
  border: 0;
  background-color: transparent;
}

.msg__text {
  margin: 0;
  white-space: pre-wrap;
}

/* 首字未到时的等待光标：让空气泡也有「正在写」的信号 */
.msg__caret {
  display: inline-block;
  width: 7px;
  height: 13px;
  border-radius: 2px;
  background-color: var(--color-link);
  animation: caret-blink 1s steps(2, start) infinite;
}

@keyframes caret-blink {
  0%,
  100% {
    opacity: 0.25;
  }

  50% {
    opacity: 1;
  }
}

.msg__chips-label {
  flex: none;
  margin-right: 2px;
  font-size: var(--font-size-aux);
  color: var(--color-text-muted);
}

/* 知识点一多就换行：不允许把一条长知识点撑出气泡外 */
.msg__chips {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 8px;
  max-width: 100%;
  margin-top: 2px;
}

.chip {
  max-width: 100%;
  padding: 2px 10px;
  border: 1px solid var(--color-border);
  border-radius: 999px;
  background-color: var(--color-surface-2);
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
  line-height: 1.6;
  overflow-wrap: anywhere;
}

/* AI 回复的 Markdown 样式（v-html 内容需要 :deep 穿透 scoped） */
/* 标题用 em 跟随正文，正文调字号时不用再逐个改标题 */
/* 引用角标：有效可点，越界只标记不跳转 */
.md-body :deep(a.citation) {
  color: var(--color-link);
  text-decoration: none;
  font-size: 0.85em;
  vertical-align: super;
}

.md-body :deep(a.citation[data-invalid]) {
  color: var(--color-danger);
  text-decoration: line-through;
  cursor: not-allowed;
}

.md-body :deep(h1),
.md-body :deep(h2),
.md-body :deep(h3),
.md-body :deep(h4) {
  margin: 14px 0 8px;
  line-height: 1.4;
}

.md-body :deep(h1) {
  font-size: 1.3em;
}

.md-body :deep(h2) {
  font-size: 1.18em;
}

.md-body :deep(h3) {
  font-size: 1.08em;
}

.md-body :deep(h4) {
  font-size: 1em;
}

.md-body :deep(h1:first-child),
.md-body :deep(h2:first-child),
.md-body :deep(h3:first-child),
.md-body :deep(p:first-child) {
  margin-top: 0;
}

.md-body :deep(p) {
  margin: 0 0 8px;
}

.md-body :deep(p:last-child) {
  margin-bottom: 0;
}

.md-body :deep(ul),
.md-body :deep(ol) {
  margin: 0 0 8px;
  padding-left: 20px;
}

.md-body :deep(li) {
  margin: 2px 0;
}

.md-body :deep(code) {
  padding: 1px 5px;
  border-radius: 4px;
  background-color: var(--color-surface-2);
  font-family: 'JetBrains Mono', 'Cascadia Code', Consolas, monospace;
  font-size: var(--font-size-ui);
}

.md-body :deep(pre) {
  margin: 8px 0;
  padding: 10px 12px;
  overflow-x: auto;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: var(--color-bg);
}

.md-body :deep(pre code) {
  padding: 0;
  background: transparent;
}

.md-body :deep(blockquote) {
  margin: 8px 0;
  padding: 4px 10px;
  border-left: 3px solid var(--color-accent);
  color: var(--color-text-muted);
}

.msg__no-source {
  margin: 8px 0 0;
  font-size: var(--font-size-aux);
  color: var(--color-text-muted);
  font-style: italic;
}

.msg__foot {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-top: 9px;
  color: var(--color-text-muted);
  font-size: 11.5px;
}

.msg__mode {
  padding: 1px 7px;
  border: 1px solid var(--color-accent-soft);
  border-radius: 6px;
  background-color: var(--color-accent-soft);
  color: var(--color-link);
}

.msg__removed {
  display: flex;
  align-items: center;
  gap: 5px;
  color: var(--color-warning);
}

.msg__dot {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background-color: var(--color-warning);
}

.msg__actions {
  display: flex;
  gap: 6px;
  margin-left: auto;
  opacity: 0;
  transition: opacity 0.15s ease;
}

.msg:hover .msg__actions {
  opacity: 1;
}

.msg__action {
  position: relative;
  padding: 1px 8px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
  line-height: 1.6;
  transition:
    color 0.12s ease,
    border-color 0.12s ease;
}

.msg__action:hover {
  border-color: var(--color-link);
  color: var(--color-link);
}

.msg__time {
  margin: 0;
  color: var(--color-text-muted);
  font-variant-numeric: tabular-nums;
}

.msg__live {
  margin: 0 0 4px;
  font-size: var(--font-size-aux);
  color: var(--color-text-muted);
}

.msg__trace {
  margin-top: 8px;
  font-size: var(--font-size-aux);
  color: var(--color-text-muted);
}

.msg__trace-summary {
  cursor: pointer;
  list-style: none;
  user-select: none;
}

.msg__trace-summary::-webkit-details-marker {
  display: none;
}

.msg__trace-summary::before {
  content: '▸ ';
}

.msg__trace[open] .msg__trace-summary::before {
  content: '▾ ';
}

.msg__trace-count {
  opacity: 0.7;
}

.msg__trace-body {
  margin-top: 6px;
  padding: 6px 10px;
  border-left: 2px solid var(--color-border);
}

.msg__trace-stages {
  margin: 0;
  padding-left: 18px;
}

.msg__trace-tools {
  margin: 6px 0 0;
  overflow-wrap: anywhere;
}

.md-body :deep(a) {
  color: var(--color-link);
}

.md-body :deep(table) {
  width: 100%;
  margin: 8px 0;
  border-collapse: collapse;
  font-size: var(--font-size-ui);
}

.md-body :deep(th),
.md-body :deep(td) {
  padding: 4px 8px;
  border: 1px solid var(--color-border);
  text-align: left;
}

.md-body :deep(th) {
  background-color: var(--color-surface-2);
}

.md-body :deep(hr) {
  margin: 12px 0;
  border: none;
  border-top: 1px solid var(--color-border);
}

/*
 * 「本轮流程」是 <summary>，本身只有一行文字高。
 * 触屏上把它撑到 44px：上下各 13px 内边距配负 margin-top，
 * 往下不会盖住回答气泡（否则那半截命中区实际点不到）。
 */
@media (pointer: coarse) {
  .msg__trace-summary {
    padding: 13px 0;
    margin: -13px 0 0;
  }

  /* 复制/重新生成只有一行字高：用伪元素把命中区扩到 44，视觉尺寸不变 */
  .msg__action::before {
    content: '';
    position: absolute;
    inset: -12px -10px;
  }
}
</style>
