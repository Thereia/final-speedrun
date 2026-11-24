import { ref } from 'vue'
import { defineStore } from 'pinia'

/** 三套主题：冷白（默认）/ 墨夜 / 纸墨，取值见 styles/base.css */
export type ThemeId = 'crisp' | 'ink' | 'paper'

export interface ThemeOption {
  id: ThemeId
  label: string
}

export const THEMES: ThemeOption[] = [
  { id: 'crisp', label: '冷白' },
  { id: 'ink', label: '墨夜' },
  { id: 'paper', label: '纸墨' },
]

/** 历史兼容：主题偏好就存这一个键，刷新后据此恢复 */
export const THEME_STORAGE_KEY = 'theme_preference'
export const DEFAULT_THEME: ThemeId = 'crisp'

/** 单击按钮的循环顺序：冷白 → 墨夜 → 纸墨 → 冷白 */
export const THEME_CYCLE: ThemeId[] = ['crisp', 'ink', 'paper']

export function isThemeId(value: string | null | undefined): value is ThemeId {
  return value === 'crisp' || value === 'ink' || value === 'paper'
}

/** 下一个主题；不认识的取值（含读坏的偏好）按回到第一个处理 */
export function nextTheme(current: ThemeId): ThemeId {
  const index = THEME_CYCLE.indexOf(current)
  return THEME_CYCLE[(index + 1) % THEME_CYCLE.length] ?? DEFAULT_THEME
}

/** 按钮文案要写当前主题的中文名，只从这里取，避免再抄一份列表 */
export function themeLabel(id: ThemeId): string {
  return THEMES.find((theme) => theme.id === id)?.label ?? id
}

export function readStoredTheme(): ThemeId {
  if (typeof localStorage === 'undefined') {
    return DEFAULT_THEME
  }
  try {
    const stored = localStorage.getItem(THEME_STORAGE_KEY)
    return isThemeId(stored) ? stored : DEFAULT_THEME
  } catch {
    // 私密模式 / 存储被禁用时读不到：退回默认主题，不影响使用
    return DEFAULT_THEME
  }
}

/** 主题挂在 <html> 上，CSS 用 :root[data-theme='…'] 换整套变量 */
export function applyTheme(id: ThemeId): void {
  if (typeof document === 'undefined') {
    return
  }
  document.documentElement.dataset.theme = id
}

export const useThemeStore = defineStore('theme', () => {
  const current = ref<ThemeId>(readStoredTheme())

  function setTheme(id: ThemeId): void {
    current.value = id
    applyTheme(id)
    if (typeof localStorage === 'undefined') {
      return
    }
    try {
      localStorage.setItem(THEME_STORAGE_KEY, id)
    } catch {
      // 写不进去就只在本次生效：不能因为存储失败把切主题也弄挂
    }
  }

  /** 顶栏只有一个按钮：点一次换下一套，不再有下拉菜单 */
  function cycleTheme(): ThemeId {
    const next = nextTheme(current.value)
    setTheme(next)
    return next
  }

  return { current, setTheme, cycleTheme }
})
