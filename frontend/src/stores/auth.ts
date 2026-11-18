import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import apiClient, { AUTH_LOGOUT_EVENT, AUTH_TOKEN_REFRESHED_EVENT } from '../api/index'

interface TokenResponse {
  access_token: string
  refresh_token: string
  token_type: string
}

/**
 * 登录态 Store。
 *
 * token 同时存在 Pinia（响应式）和 localStorage（刷新页面后恢复）：
 * - 读：用 Pinia 里的 ref 驱动界面
 * - 写：登录/注册/登出时两边一起更新
 *
 * axios 响应拦截器遇到 401 会先尝试用 refresh_token 续期，续期失败才广播 `auth:logout`；
 * 本 store 监听后清理本地 token，App.vue 随之切回登录页。
 * 续期成功时拦截器广播 `auth:tokens-refreshed`，这里把 Pinia 里的 ref 同步成新 token，
 * 否则内存里一直挂着过期的那一个。
 */
export const useAuthStore = defineStore('auth', () => {
  const accessToken = ref<string | null>(localStorage.getItem('access_token'))
  const username = ref<string | null>(localStorage.getItem('username'))

  const isLoggedIn = computed<boolean>(() => !!accessToken.value)

  function persistTokens(tokens: TokenResponse, name: string): void {
    accessToken.value = tokens.access_token
    username.value = name
    localStorage.setItem('access_token', tokens.access_token)
    localStorage.setItem('refresh_token', tokens.refresh_token)
    localStorage.setItem('username', name)
  }

  async function login(usernameInput: string, password: string): Promise<void> {
    const res = await apiClient.post<TokenResponse>('/auth/login', {
      username: usernameInput,
      password,
    })
    persistTokens(res.data, usernameInput)
  }

  async function register(usernameInput: string, password: string): Promise<void> {
    const res = await apiClient.post<TokenResponse>('/auth/register', {
      username: usernameInput,
      password,
    })
    persistTokens(res.data, usernameInput)
  }

  function logout(): void {
    accessToken.value = null
    username.value = null
    localStorage.removeItem('access_token')
    localStorage.removeItem('refresh_token')
    localStorage.removeItem('username')
    // 会话 ID 属于上一个登录用户，留到下次登录会让新用户续进别人的会话
    localStorage.removeItem('chat_session_id')
  }

  // 监听 axios 拦截器广播的登录态失效事件（token 过期/被吊销时触发）
  window.addEventListener(AUTH_LOGOUT_EVENT, logout)

  // 拦截器自动续期成功后只写了 localStorage，这里把响应式状态跟上，
  // 免得界面上还挂着旧 token（刷新页面时会再从 localStorage 恢复一次）
  window.addEventListener(AUTH_TOKEN_REFRESHED_EVENT, (event) => {
    const tokens = (event as CustomEvent<Partial<TokenResponse>>).detail
    if (!tokens?.access_token) {
      return
    }
    accessToken.value = tokens.access_token
  })

  return { accessToken, username, isLoggedIn, login, register, logout }
})
