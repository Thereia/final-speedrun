/**
 * 复制纯文本。
 *
 * 优先用 Clipboard API；它在非 https / 老浏览器里不存在，或者被权限策略拒绝，
 * 这时退回 `document.execCommand('copy')`（已废弃但仍是最广的兜底）。
 * 两条路都失败时返回 false，由调用方给出可见提示——绝不静默失败。
 */
export async function copyText(text: string): Promise<boolean> {
  if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text)
      return true
    } catch {
      // 权限被拒 / 非安全上下文：继续尝试降级路径
    }
  }
  return legacyCopy(text)
}

/** 退化路径：临时 textarea + execCommand，用完立刻移除，不污染页面与焦点 */
function legacyCopy(text: string): boolean {
  if (typeof document === 'undefined' || !document.body) {
    return false
  }
  const area = document.createElement('textarea')
  area.value = text
  area.setAttribute('readonly', '')
  // 放到视口外：避免页面滚动或闪烁
  area.style.position = 'fixed'
  area.style.top = '-1000px'
  area.style.opacity = '0'
  document.body.appendChild(area)

  const activeElement = document.activeElement as HTMLElement | null
  try {
    area.select()
    area.setSelectionRange(0, area.value.length)
    return typeof document.execCommand === 'function' && document.execCommand('copy')
  } catch {
    return false
  } finally {
    document.body.removeChild(area)
    activeElement?.focus?.()
  }
}
