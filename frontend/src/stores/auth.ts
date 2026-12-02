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
  /**
   * 登出原因，只在登录页展示一次。
   * 改密 / 删号的成功提示必须活到登录页——调用 logout() 会立刻卸载发起的弹层，
   * 提示留在弹层里等于没提示。
   */
  const notice = ref('')

  /**
   * 本地形态：后端不要求登录（单用户）。
   *
   * 由 `/api/runtime` 决定，不在前端复制判断逻辑——形态的判据是后端的库类型，
   * 前端拿不到，复制一份两份迟早不同步。
   */
  const localMode = ref(false)
  /** `/api/runtime` 是否已经问过。没问完之前不画登录页，避免闪一下。 */
  const isReady = ref(false)

  const isLoggedIn = computed<boolean>(() => localMode.value || !!accessToken.value)

  /**
   * 启动时问一次后端的运行形态。
   *
   * 失败按「要登录」处理（fail closed）：连不上后端时显示登录页，
   * 好过把一个可能属于别人的工作区直接打开。
   */
  async function loadRuntime(): Promise<void> {
    try {
      const res = await apiClient.get<{ auth_enabled: boolean; username: string | null }>(
        '/runtime',
      )
      localMode.value = !res.data.auth_enabled
      if (localMode.value && res.data.username) {
        username.value = res.data.username
      }
    } catch {
      localMode.value = false
    } finally {
      isReady.value = true
    }
  }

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
    notice.value = ''
  }

  async function register(usernameInput: string, password: string): Promise<void> {
    const res = await apiClient.post<TokenResponse>('/auth/register', {
      username: usernameInput,
      password,
    })
    persistTokens(res.data, usernameInput)
    notice.value = ''
  }

  /**
   * 修改密码。成功返回 true，失败原样抛给调用方展示后端 message。
   *
   * 后端改密成功后会吊销已签发的 access token，因此调用方必须接着 `logout()`；
   * 这里不自动登出，保持「store 只做请求、界面决定去向」的分工。
   */
  async function changePassword(oldPassword: string, newPassword: string): Promise<boolean> {
    await apiClient.post('/auth/password', {
      old_password: oldPassword,
      new_password: newPassword,
    })
    return true
  }

  /** 删除账号。成功后同样需要调用方 `logout()`；失败抛错。 */
  async function deleteAccount(password: string): Promise<boolean> {
    // DELETE 的 body 必须放在 config.data 里，axios 没有第二个数据参数
    await apiClient.delete('/auth/account', { data: { password } })
    return true
  }

  function logout(message = ''): void {
    notice.value = message
    accessToken.value = null
    username.value = null
    localStorage.removeItem('access_token')
    localStorage.removeItem('refresh_token')
    localStorage.removeItem('username')
    // 工作区指针属于上一个登录用户，留到下次登录会让新用户续进别人的工作区
    localStorage.removeItem('chat_session_id')
  }

  // 监听 axios 拦截器广播的登录态失效事件（token 过期/被吊销时触发）。
  // 必须包一层箭头函数：addEventListener 会把 Event 当第一个参数传进来，
  // 直接挂 logout 会让它收到的事件对象变成「登出提示文案」。
  window.addEventListener(AUTH_LOGOUT_EVENT, () => logout())

  // 拦截器自动续期成功后只写了 localStorage，这里把响应式状态跟上，
  // 免得界面上还挂着旧 token（刷新页面时会再从 localStorage 恢复一次）
  window.addEventListener(AUTH_TOKEN_REFRESHED_EVENT, (event) => {
    const tokens = (event as CustomEvent<Partial<TokenResponse>>).detail
    if (!tokens?.access_token) {
      return
    }
    accessToken.value = tokens.access_token
  })

  return {
    accessToken,
    username,
    notice,
    isLoggedIn,
    localMode,
    isReady,
    loadRuntime,
    login,
    register,
    changePassword,
    deleteAccount,
    logout,
  }
})
