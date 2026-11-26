<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { downloadFileBlob, fetchFilePageImages } from '../../api/files'
import { openPdfAt } from '../../lib/open-pdf'
import { useNotebooksStore } from '../../stores/notebooks'
import { usePreviewStore } from '../../stores/preview'

const preview = usePreviewStore()
const notebooksStore = useNotebooksStore()

const src = ref('')
const loading = ref(false)
const error = ref<string | null>(null)
/** 原 file_id 失效、按文件名找回来的情况，给用户一句说明 */
const relocated = ref(false)
/** 当前这页有几张图；null = 不显示（没抽过 / 这页没图 / 不是 PDF） */
const pageImageCount = ref<number | null>(null)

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

/** 旧消息的 file_id 可能指向已删/重传的文件：按文件名在当前笔记本里再找一次 */
function fileIdByTitle(title: string): string | null {
  const files = notebooksStore.currentNotebook?.files ?? []
  return files.find((file) => file.title === title)?.file_id ?? null
}

/**
 * 问一下这一页有几张图（S2）。
 *
 * 只影响页头那一行：取不到、老文件没抽过、这页没图，都当「不显示」，绝不挡住原文预览。
 */
async function loadPageImages(): Promise<void> {
  pageImageCount.value = null
  const target = preview.target
  if (!target || !isPdf.value || target.page === null) {
    return
  }
  const fileId = target.fileId || fileIdByTitle(target.title)
  if (!fileId) {
    return
  }
  try {
    const images = await fetchFilePageImages(target.notebookId, fileId)
    // 加载期间用户可能已经点到另一条引用
    if (preview.target !== target) {
      return
    }
    const hit = images.pages.find((item) => item.page_number === target.page)
    pageImageCount.value = hit ? hit.count : null
  } catch {
    pageImageCount.value = null
  }
}

async function load(): Promise<void> {
  revoke()
  src.value = ''
  error.value = null
  relocated.value = false

  const target = preview.target
  if (!target || !isPdf.value) {
    return
  }

  const candidates: string[] = []
  if (target.fileId) {
    candidates.push(target.fileId)
  }
  const byTitle = fileIdByTitle(target.title)
  if (byTitle && !candidates.includes(byTitle)) {
    candidates.push(byTitle)
  }
  if (candidates.length === 0) {
    return
  }

  loading.value = true
  for (const fileId of candidates) {
    try {
      const blob = await downloadFileBlob(target.notebookId, fileId)
      // 加载期间用户可能已经点到另一条引用
      if (preview.target !== target) {
        loading.value = false
        return
      }
      objectUrl = URL.createObjectURL(blob)
      src.value =
        target.page !== null ? `${objectUrl}#page=${target.page}` : objectUrl
      relocated.value = fileId !== target.fileId
      loading.value = false
      return
    } catch {
      // 换下一个候选（通常是按文件名找回来的那份）
    }
  }

  loading.value = false
  if (preview.target === target) {
    error.value = '原文件已不在这个笔记本里（可能被删除或替换）'
  }
}

watch(
  () => preview.target,
  () => {
    void load()
    void loadPageImages()
  },
  { immediate: true },
)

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
      <span v-if="relocated" class="source-viewer__note">已按文件名重新定位</span>
      <span class="source-viewer__page">
        {{ preview.target.page !== null ? `第 ${preview.target.page} 页` : '整份' }}<template
          v-if="pageImageCount"
        > · {{ pageImageCount }} 张图</template>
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
      <p v-if="!preview.target.fileId && !fileIdByTitle(preview.target.title)" class="source-viewer__hint">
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
  border-top: 1px solid var(--color-border);
  background-color: var(--color-bg);
}

.source-viewer__head {
  display: flex;
  flex: none;
  align-items: center;
  gap: 8px;
  padding: 9px 14px;
  border-bottom: 1px solid var(--color-border);
}

.source-viewer__title {
  overflow: hidden;
  color: var(--color-text);
  font-size: 12.5px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.source-viewer__note {
  padding: 0 6px;
  border-radius: 4px;
  background-color: var(--color-surface-2);
  color: var(--color-text-muted);
  font-size: 11px;
  white-space: nowrap;
}

.source-viewer__page {
  margin-left: auto;
  color: var(--color-text-faint);
  font-size: 11.5px;
  white-space: nowrap;
}

.source-viewer__close {
  padding: 0 4px;
  border: 0;
  border-radius: var(--radius-sm);
  background: none;
  color: var(--color-text-faint);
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
  border: 0;
  background: none;
  color: var(--color-link);
  text-decoration: underline;
  text-underline-offset: 2px;
}
</style>
