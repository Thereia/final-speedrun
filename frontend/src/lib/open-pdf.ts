import { downloadFileBlob } from '../api/files'

/**
 * 在浏览器新标签页里打开文件原文的指定页。
 *
 * 前端拿不到文件在磁盘上的路径，只能先取回二进制、转成 blob: URL 再交给浏览器。
 * 只有 PDF 有页码定位能力；页码无效（缺失 / 0 / 负数 / 小数）时打开文件本身，
 * 不拼 `#page=N`——拼一个错误页码比不定位更糟。
 */

/** blob: URL 的回收延迟：新标签页要时间读完文件，太早 revoke 会白屏 */
const REVOKE_DELAY_MS = 60_000

/** 有效页码：正整数。其余（null / undefined / 0 / 负数 / 小数 / NaN）一律当作没有 */
function normalizePage(page: number | null | undefined): number | null {
  return typeof page === 'number' && Number.isInteger(page) && page > 0 ? page : null
}

/**
 * 打开 `notebookId` 下 `fileId` 对应文件的第 `page` 页。
 *
 * 返回 true 表示「已经发起打开动作」，不代表一定成功：
 * 被弹窗拦截时浏览器行为不可靠（不同浏览器返回值不同，`noopener` 下还可能恒为 null），
 * 所以**不要**用 `window.open` 的返回值判断失败。
 *
 * 取文件失败时不会打开任何窗口，异常原样抛给调用方去提示。
 */
export async function openPdfAt(
  notebookId: string,
  fileId: string,
  page: number | null | undefined,
): Promise<boolean> {
  const blob = await downloadFileBlob(notebookId, fileId)
  const objectUrl = URL.createObjectURL(blob)

  const pageNumber = normalizePage(page)
  const target = pageNumber === null ? objectUrl : `${objectUrl}#page=${pageNumber}`

  // 忽略返回值：弹窗被拦截时它可能为 null，但这不代表打开失败（见函数注释）
  window.open(target, '_blank', 'noopener')

  setTimeout(
    () => URL.revokeObjectURL(objectUrl),
    REVOKE_DELAY_MS, // 不能立刻 revoke：新标签页还在读这个 URL
  )

  return true
}
