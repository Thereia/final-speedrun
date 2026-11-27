import type { FileKnowledgePoints } from '../api/files'

/**
 * 文件级知识点（Q2）的文案：状态 → 一句人话。
 *
 * 为什么要一个纯函数模块：同一份状态在**两个地方**显示（详情页折叠区、出题卡片上
 * 的提炼进度），两处各写一遍 v-if 一定会有一天不一致——「详情页说没有文字、卡片说
 * 正在整理」这种自相矛盾就是从这里来的。所以判定只写一份，模板只做渲染。
 *
 * 一条原则：**没有清单就说没有清单，不拿 0 个点冒充「整理好了」。** 六个状态各对应
 * 一句不同的话，不许合并成两句。
 */

/** 折叠区会不会出现：还没提炼过就什么都不显示，别摆一个永远空的框 */
export function shouldShowPoints(view: FileKnowledgePoints | null): boolean {
  if (!view) {
    return false
  }
  if (view.status === 'missing') {
    return false
  }
  // 扫描件没有可提取的文字，但这句话本身要能看见——用户需要知道「不是坏了」
  return true
}

/** 折叠区标题：`这份资料的知识点（12）` */
export function pointsTitle(view: FileKnowledgePoints): string {
  return `这份资料的知识点（${view.points.length}）`
}

/** 正在整理：`正在整理这份资料的知识点（1/3）` */
export function extractionProgressText(done: number, total: number): string {
  return `正在整理这份资料的知识点（${done}/${total}）`
}

/**
 * 这次提炼是不是**在途**。
 *
 * `batch_total > 0 && batch_done < batch_total` 就是在途：服务端每完成一批刷一次
 * `batch_done`。不用 `status` 判是因为在途时它写的是 `failed`（五个状态里唯一一个
 * 「还不是成功、但可以重试」），拿它当「失败」显示会让用户以为坏了一次。
 */
export function isExtractionInFlight(view: FileKnowledgePoints | null): boolean {
  if (!view) {
    return false
  }
  return view.batch_total > 0 && view.batch_done < view.batch_total
}

/** 在途时那句话（卡片与详情页共用） */
export function inFlightTextOf(view: FileKnowledgePoints): string {
  return extractionProgressText(view.batch_done, view.batch_total)
}

/**
 * 状态那一句。`ok` 返回 null（有清单就不需要解释）。
 *
 * 每一句都直接答「用户接下来会看到什么」，不是错误码翻译：
 * - 扫描件：不会出这份资料的题
 * - 空：出题会改用抽样，不影响出题
 * - failed / gave_up：下次出题再试 / 不再自动重试
 */
export function pointsStatusText(view: FileKnowledgePoints): string | null {
  switch (view.status) {
    case 'ok':
      return view.points.length === 0 ? '这份资料还没有可用的知识点' : null
    case 'no_text_layer':
      return '这份资料没有可提取的文字（扫描件），不会用它出题'
    case 'empty':
      return '这份资料没提炼出知识点，出题时会改用抽样'
    case 'failed':
      return '上次整理没有成功，下次出题时会再试'
    case 'gave_up':
      return '连续两次没整理成功，出题时会改用抽样'
    case 'missing':
    default:
      return null
  }
}

/** `truncated` 的提示：覆盖是有条件的，4 万字以内才完整 */
export function truncatedText(view: FileKnowledgePoints): string | null {
  return view.truncated ? '内容较长，仅整理了前 10 批' : null
}

/** 一条知识点右侧的出处：`第 3 页` / 章名 / 两者都没有就不显示 */
export function pointMetaText(point: {
  chapter: string
  page: number | null
}): string | null {
  const parts: string[] = []
  if (point.chapter && point.chapter !== '未标注') {
    parts.push(point.chapter)
  }
  if (point.page !== null && point.page !== undefined) {
    parts.push(`第 ${point.page} 页`)
  }
  return parts.length > 0 ? parts.join(' · ') : null
}
