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

/** 后端 FastAPI 的错误响应体：HTTPException 的 detail 或 422 校验错误的 detail 数组 */
interface ApiErrorBody {
  detail?: string | Array<{ msg?: string; loc?: Array<string | number> }>
}

/** 统一错误事件名：任意组件可 window.addEventListener(API_ERROR_EVENT, ...) 接管提示 */
export const API_ERROR_EVENT = 'api:error'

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
    const detailMessage = pickDetailMessage(axiosError.response?.data?.detail)
    const fallback = status
      ? `请求失败（HTTP ${status}）`
      : axiosError.code === 'ECONNABORTED'
        ? '请求超时，请稍后重试'
        : axiosError.message || '网络异常，请检查后端服务是否已启动'
    return new ApiRequestError(detailMessage ?? fallback, status, axiosError.response?.data)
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

// 只对非 FormData 请求写 Content-Type: application/json；
// 上传场景必须交给浏览器自动补 multipart boundary，手写会导致解析失败。
http.interceptors.request.use((config: InternalAxiosRequestConfig) => {
  const isFormData = typeof FormData !== 'undefined' && config.data instanceof FormData
  if (!isFormData) {
    config.headers.set('Content-Type', 'application/json')
  }
  return config
})

http.interceptors.response.use(
  (response) => response,
  (error: unknown) => {
    const apiError = normalizeError(error)
    notifyError(apiError)
    return Promise.reject(apiError)
  },
)

export default http
