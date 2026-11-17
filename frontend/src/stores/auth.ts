import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import apiClient from '../api/index'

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
 * axios 响应拦截器遇到 401 会广播 `auth:logout`，本 store 监听后清理本地 token，
 * App.vue 随之切回登录页。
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
  window.addEventListener('auth:logout', logout)

  return { accessToken, username, isLoggedIn, login, register, logout }
})
