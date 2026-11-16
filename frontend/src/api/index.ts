import axios, {
  type AxiosError,
  type AxiosInstance,
  type InternalAxiosRequestConfig,
} from 'axios'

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

// 只对非 FormData 请求写 Content-Type: application/json；
// 上传场景必须交给浏览器自动补 multipart boundary，手写会导致解析失败。
http.interceptors.request.use((config: InternalAxiosRequestConfig) => {
  const isFormData = typeof FormData !== 'undefined' && config.data instanceof FormData
  if (!isFormData) {
    config.headers.set('Content-Type', 'application/json')
  }

  // 所有请求自动带 JWT；登录/注册接口此时还没有 token，读到 null 直接跳过
  const token = typeof localStorage === 'undefined' ? null : localStorage.getItem('access_token')
  if (token) {
    config.headers.set('Authorization', `Bearer ${token}`)
  }
  return config
})

http.interceptors.response.use(
  (response) => response,
  (error: unknown) => {
    const url = axios.isAxiosError(error) ? error.config?.url : undefined
    const apiError = normalizeError(error)

    // token 过期 / 被吊销 / 签名无效：清本地登录态并广播，App.vue 切回登录页
    if (apiError.status === 401 && !isAuthEndpoint(url)) {
      clearStoredAuth()
      notifyLogout()
    }

    notifyError(apiError)
    return Promise.reject(apiError)
  },
)

export default http
