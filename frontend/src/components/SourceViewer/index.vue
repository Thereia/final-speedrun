<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { downloadFileBlob } from '../../api/files'
import { openPdfAt } from '../../lib/open-pdf'
import { usePreviewStore } from '../../stores/preview'

const preview = usePreviewStore()

const src = ref('')
const loading = ref(false)
const error = ref<string | null>(null)

/** 只有 PDF 能在浏览器里直接翻页；DOCX 显示片段 + 新标签打开 */
const isPdf = computed<boolean>(() =>
  (preview.target?.title ?? '').toLowerCase().endsWith('.pdf'),
)

let objectUrl: string | null = null

function revoke(): void {
  if (objectUrl) {
    URL.revokeObjectURL(objectUrl)
    objectUrl = null
  }
}

async function load(): Promise<void> {
  revoke()
  src.value = ''
  error.value = null
  const target = preview.target
  if (!target || !isPdf.value || !target.fileId) {
    return
  }

  const requested = target
  loading.value = true
  try {
    const blob = await downloadFileBlob(requested.notebookId, requested.fileId)
    // 加载期间用户可能已经点到另一条引用
    if (preview.target !== requested) {
      return
    }
    objectUrl = URL.createObjectURL(blob)
    src.value =
      requested.page !== null ? `${objectUrl}#page=${requested.page}` : objectUrl
  } catch {
    if (preview.target === requested) {
      error.value = '原文加载失败，可以试试在新标签打开'
    }
  } finally {
    loading.value = false
  }
}

watch(() => preview.target, load, { immediate: true })

onUnmounted(revoke)

async function openInNewTab(): Promise<void> {
  const target = preview.target
  if (target) {
    await openPdfAt(target.notebookId, target.fileId, target.page)
  }
}
</script>

<template>
  <section v-if="preview.target" class="source-viewer" aria-label="原文预览">
    <header class="source-viewer__head">
      <span class="source-viewer__title" :title="preview.target.title">
        {{ preview.target.title }}
      </span>
      <span class="source-viewer__page">
        {{ preview.target.page !== null ? `第 ${preview.target.page} 页` : '整份' }}
      </span>
      <button
        type="button"
        class="source-viewer__close"
        aria-label="关闭原文"
        @click="preview.close()"
      >
        ×
      </button>
    </header>

    <div class="source-viewer__body">
      <p v-if="!preview.target.fileId" class="source-viewer__hint">
        这条旧引用没有文件信息，回不到原文；编号与片段文字仍以正文为准。
      </p>
      <p v-else-if="!isPdf" class="source-viewer__hint">
        DOCX 暂不支持在线预览。
        <button type="button" class="source-viewer__link" @click="openInNewTab">
          在新标签打开
        </button>
      </p>
      <p v-else-if="loading" class="source-viewer__hint">正在加载原文…</p>
      <p v-else-if="error" class="source-viewer__hint">
        {{ error }}
        <button type="button" class="source-viewer__link" @click="openInNewTab">
          在新标签打开
        </button>
      </p>
      <iframe v-else-if="src" class="source-viewer__frame" :src="src" :title="preview.target.title" />
    </div>
  </section>
</template>

<style scoped>
.source-viewer {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-height: 0;
  background-color: var(--color-bg);
}

.source-viewer__head {
  display: flex;
  flex: none;
  align-items: center;
  gap: 8px;
  padding: 8px 12px;
  border-bottom: 1px solid var(--color-border);
}

.source-viewer__title {
  overflow: hidden;
  color: var(--color-text);
  font-size: var(--font-size-aux);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.source-viewer__page {
  margin-left: auto;
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
  white-space: nowrap;
}

.source-viewer__close {
  padding: 0 4px;
  border-radius: var(--radius-sm);
  color: var(--color-text-muted);
  font-size: 16px;
  line-height: 1.2;
}

.source-viewer__close:hover {
  color: var(--color-text);
  background-color: var(--color-surface-2);
}

.source-viewer__body {
  display: flex;
  flex: 1;
  min-height: 0;
}

.source-viewer__frame {
  flex: 1;
  width: 100%;
  height: 100%;
  border: 0;
  background-color: var(--color-surface-2);
}

.source-viewer__hint {
  margin: 0;
  padding: 12px;
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
}

.source-viewer__link {
  color: var(--color-link);
  text-decoration: underline;
  text-underline-offset: 2px;
}
</style>
