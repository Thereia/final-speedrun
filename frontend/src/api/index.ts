import axios, {
  type AxiosError,
  type AxiosInstance,
  type InternalAxiosRequestConfig,
} from 'axios'

/**
 * 给 axios 配置补两个内部标记。
 *
 * 标记挂在 config 上而不是模块级变量：并发请求各查各的，不能互相污染
 * （一个请求重试过一次，不代表别的请求也重试过）。
 */
declare module 'axios' {
  interface AxiosRequestConfig {
    /** 内部刷新请求：不走自动刷新，否则 /auth/refresh 自己 401 会一路递归下去 */
    skipAuthRefresh?: boolean
    /** 已经用新 token 重放过一次：再次 401 直接登出，防止无限重试 */
    authRetried?: boolean
  }
}

/**
 * 前端统一接口错误。
 *
 * axios 的失败形态有多种（HTTP 4xx/5xx、超时、断网、取消），
 * 拦截器统一收敛成这个类型，视图/Store 只需读 `message` / `status`。
 */
export class ApiRequestError extends Error {
  readonly status?: number
  readonly detail?: unknown

  constructor(message: string, status?: number, detail?: unknown) {
    super(message)
    this.name = 'ApiRequestError'
    this.status = status
    this.detail = detail
  }
}

/** 后端错误响应体：旧版 FastAPI 的 detail，或全局异常中间件的 {code, message, trace_id} */
interface ApiErrorBody {
  detail?: string | Array<{ msg?: string; loc?: Array<string | number> }>
  code?: number
  message?: string
  trace_id?: string
}

/** 统一错误事件名：任意组件可 window.addEventListener(API_ERROR_EVENT, ...) 接管提示 */
export const API_ERROR_EVENT = 'api:error'

/** 登录态失效事件名：401 时由响应拦截器广播，App.vue / auth store 监听后切回登录页 */
export const AUTH_LOGOUT_EVENT = 'auth:logout'

/**
 * token 续期事件名：拦截器自动换到新 token 后广播。
 *
 * 续期发生在拦截器里，Pinia 的 auth store 看不到这次写入；
 * 不广播的话 store 里的 accessToken 会一直停在旧值上。
 */
export const AUTH_TOKEN_REFRESHED_EVENT = 'auth:tokens-refreshed'

/** 续期成功后广播的 payload（对应后端 TokenResponse 里的两个 token） */
export interface TokenPair {
  access_token: string
  refresh_token: string
}

function pickDetailMessage(detail: ApiErrorBody['detail']): string | undefined {
  if (typeof detail === 'string' && detail.trim().length > 0) {
    return detail
  }
  if (Array.isArray(detail)) {
    const first = detail[0]
    if (first && typeof first.msg === 'string') {
      return first.msg
    }
  }
  return undefined
}

/** 把任意异常收敛为 ApiRequestError（解析后端 detail，缺失时给出可读兜底文案） */
export function normalizeError(error: unknown): ApiRequestError {
  if (error instanceof ApiRequestError) {
    return error
  }

  if (axios.isAxiosError(error)) {
    const axiosError = error as AxiosError<ApiErrorBody>
    const status = axiosError.response?.status
    const body = axiosError.response?.data
    // 新后端统一 envelope 用 message；保留 detail 兼容旧接口 / FastAPI 原生错误
    const detailMessage =
      pickDetailMessage(body?.detail) ??
      (typeof body?.message === 'string' && body.message.trim().length > 0
        ? body.message
        : undefined)
    const fallback = status
      ? `请求失败（HTTP ${status}）`
      : axiosError.code === 'ECONNABORTED'
        ? '请求超时，请稍后重试'
        : axiosError.message || '网络异常，请检查后端服务是否已启动'
    return new ApiRequestError(detailMessage ?? fallback, status, body)
  }

  if (error instanceof Error) {
    return new ApiRequestError(error.message)
  }

  return new ApiRequestError('未知错误')
}

function notifyError(error: ApiRequestError): void {
  if (typeof window === 'undefined') {
    return
  }
  window.dispatchEvent(new CustomEvent<ApiRequestError>(API_ERROR_EVENT, { detail: error }))
}

function notifyTokenRefreshed(tokens: TokenPair): void {
  if (typeof window === 'undefined') {
    return
  }
  window.dispatchEvent(new CustomEvent<TokenPair>(AUTH_TOKEN_REFRESHED_EVENT, { detail: tokens }))
}

/**
 * 全局 axios 实例。
 *
 * baseURL 固定 '/api'：开发时由 Vite 代理转发到 localhost:8000，
 * 生产时前后端同源（FastAPI StaticFiles 托管 dist）。
 */
const http: AxiosInstance = axios.create({
  baseURL: '/api',
  timeout: 120_000, // Agent 链路（LLM 多轮）耗时较长，留足超时
  headers: {
    Accept: 'application/json',
  },
})

/** 登录/注册自身返回 401 时只提示错误，不广播“登录态失效” */
const AUTH_ENDPOINTS = ['/auth/login', '/auth/register']

function isAuthEndpoint(url?: string): boolean {
  return !!url && AUTH_ENDPOINTS.some((endpoint) => url.endsWith(endpoint))
}

function clearStoredAuth(): void {
  if (typeof localStorage === 'undefined') {
    return
  }
  localStorage.removeItem('access_token')
  localStorage.removeItem('refresh_token')
  localStorage.removeItem('username')
}

function notifyLogout(): void {
  if (typeof window === 'undefined') {
    return
  }
  window.dispatchEvent(new CustomEvent(AUTH_LOGOUT_EVENT))
}

/**
 * 登录态失效的统一收尾：清 token + 广播 auth:logout。
 *
 * 导出去给原生 fetch 的流式接口复用（见 api/chat.ts），
 * 否则两条链路各写一份清理逻辑，迟早漏掉某处。
 */
export function handleAuthFailure(): void {
  clearStoredAuth()
  notifyLogout()
}

/**
 * 用 refresh_token 换一对新 token，成功返回新的 access_token。
 *
 * 返回 null 表示续期失败（没有 refresh_token / 后端拒绝 / 网络异常）。
 * 这里刻意不登出：一次 401 风暴里可能有多个请求等同一个结果，
 * 登出只该由触发方统一做一次。
 */
async function requestFreshToken(): Promise<string | null> {
  if (typeof localStorage === 'undefined') {
    return null
  }
  const refreshToken = localStorage.getItem('refresh_token')
  // 没有 refresh_token 就无从续期，交给调用方走登出
  if (!refreshToken) {
    return null
  }

  try {
    const { data } = await http.post<TokenPair>(
      '/auth/refresh',
      { refresh_token: refreshToken },
      // 刷新请求不能走自动刷新，否则它自己 401 时会递归调用自己
      { skipAuthRefresh: true },
    )
    // 后端契约缺失时按续期失败处理，别把 undefined 写进 localStorage
    if (!data?.access_token || !data?.refresh_token) {
      return null
    }
    // 后端每次刷新都会轮换 refresh_token，两个都要落库，否则续期一次后再也刷不动
    localStorage.setItem('access_token', data.access_token)
    localStorage.setItem('refresh_token', data.refresh_token)
    notifyTokenRefreshed(data)
    return data.access_token
  } catch {
    // refresh_token 过期 / 被吊销 / 网络异常：都按登录态失效处理
    return null
  }
}

/** 同一时刻只允许一个续期请求在飞；并发 401 全部等这一个 Promise */
let inflightRefresh: Promise<string | null> | null = null

/**
 * 按需续期 access_token，并发请求共享同一次刷新。
 *
 * 导出给流式接口复用：两条链路必须共用同一个 in-flight Promise，
 * 否则同时 401 时会各刷各的，后端换票互相覆盖。
 */
export function refreshAccessToken(): Promise<string | null> {
  if (!inflightRefresh) {
    inflightRefresh = requestFreshToken().finally(() => {
      inflightRefresh = null
    })
  }
  return inflightRefresh
}

// 只对非 FormData 请求写 Content-Type: application/json；
// 上传场景必须交给浏览器自动补 multipart boundary，手写会导致解析失败。
http.interceptors.request.use((config: InternalAxiosRequestConfig) => {
  const isFormData = typeof FormData !== 'undefined' && config.data instanceof FormData
  if (!isFormData) {
    config.headers.set('Content-Type', 'application/json')
  }

  // 所有请求自动带 JWT；登录/注册接口此时还没有 token，读到 null 直接跳过。
  // 每次现读 localStorage：续期写入的新 token 下一次请求就能用上
  const token = typeof localStorage === 'undefined' ? null : localStorage.getItem('access_token')
  if (token) {
    config.headers.set('Authorization', `Bearer ${token}`)
  }
  return config
})

http.interceptors.response.use(
  (response) => response,
  async (error: unknown) => {
    const apiError = normalizeError(error)
    const config = axios.isAxiosError(error) ? error.config : undefined
    const url = config?.url

    // 内部刷新请求自身的失败：调用方会把「换不到票」折算成登录态失效，
    // 这里再往上报一次，只会在同一个失败上叠两条提示
    if (config?.skipAuthRefresh) {
      return Promise.reject(apiError)
    }

    // 登录/注册自身 401 是「密码错」，不是登录态失效，别拿 refresh_token 去救
    if (apiError.status === 401 && !isAuthEndpoint(url)) {
      // 只有没重放过、且需要续期的请求才去换票；重放标记保证每个请求最多重试一次
      if (config && !config.authRetried) {
        const accessToken = await refreshAccessToken()
        if (accessToken) {
          // 请求拦截器会从 localStorage 重新取 Authorization，无需手工改头
          return http.request({ ...config, authRetried: true })
        }
      }

      // 走到这里说明确实救不回来了：没有 refresh_token / 刷新被拒 / 重放后仍 401
      // （token 过期、被吊销、签名无效），清本地登录态并广播，App.vue 切回登录页
      handleAuthFailure()
    }

    notifyError(apiError)
    return Promise.reject(apiError)
  },
)

export default http
