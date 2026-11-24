// @vitest-environment jsdom
import { beforeEach, describe, expect, it } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import {
  DEFAULT_THEME,
  THEMES,
  THEME_STORAGE_KEY,
  readStoredTheme,
  useThemeStore,
} from '../stores/theme'

beforeEach(() => {
  localStorage.clear()
  delete document.documentElement.dataset.theme
})

describe('主题偏好', () => {
  it('没有记录时用默认的冷白', () => {
    expect(DEFAULT_THEME).toBe('crisp')
    expect(readStoredTheme()).toBe('crisp')
  })

  it('存了不认识的值时退回冷白，不把页面弄成没样式', () => {
    localStorage.setItem(THEME_STORAGE_KEY, 'neon')
    expect(readStoredTheme()).toBe('crisp')
  })

  it('切主题：挂到 <html> 上并写 localStorage', () => {
    setActivePinia(createPinia())
    const store = useThemeStore()

    store.setTheme('ink')

    expect(store.current).toBe('ink')
    expect(document.documentElement.dataset.theme).toBe('ink')
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe('ink')
  })

  it('刷新后（新的 store）读回上次选择', () => {
    localStorage.setItem(THEME_STORAGE_KEY, 'paper')
    setActivePinia(createPinia())

    const store = useThemeStore()

    expect(store.current).toBe('paper')
  })

  it('三套主题都有中文名', () => {
    expect(THEMES.map((theme) => theme.label)).toEqual(['冷白', '墨夜', '纸墨'])
  })
})
