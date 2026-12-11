/**
 * 类型化请求封装——全站唯一的 fetch 出口。
 *
 * 职责：
 * - 统一拼 Base URL（环境变量注入，绝不硬编码）与 JSON 序列化
 * - 自动附加 Bearer 访问令牌；令牌经 bindAuthHooks 注入，避免与 store 循环依赖
 * - 401 → 单飞刷新（并发 401 只发一次 refresh）→ 重放原请求一次
 * - 4xx 不重试；5xx / 网络故障最多重试 3 次（指数退避）
 * - fetch 抛网络异常 → OFFLINE 错误（页面据此显示离线提示）
 * - 非流式请求统一带 credentials: 'include'，让 HttpOnly 刷新 Cookie 可被携带
 */
import { ApiError } from '../utils/errors'

const BASE_URL = import.meta.env.VITE_API_BASE_URL ?? 'http://localhost:8000'

interface AuthHooks {
  getAccessToken: () => string | null
  doRefresh: () => Promise<void>
  /** 刷新也失败 = 会话彻底失效：清状态、踢回登录页 */
  onAuthLost: () => void
}

let hooks: AuthHooks = {
  getAccessToken: () => null,
  doRefresh: async () => {},
  onAuthLost: () => {},
}

/** main.ts 启动时由 auth store 调用，把令牌读写与刷新动作桥接进来 */
export function bindAuthHooks(next: AuthHooks): void {
  hooks = next
}

export interface RequestOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'DELETE' | 'PATCH'
  body?: unknown
  formData?: FormData
  /** 匿名接口（登录/注册/刷新）设为 false，不附令牌、不触发 401 刷新 */
  auth?: boolean
  signal?: AbortSignal
}

// ---------- 401 单飞刷新 ----------
let refreshInFlight: Promise<void> | null = null

function refreshSingleFlight(): Promise<void> {
  refreshInFlight ??= hooks.doRefresh().finally(() => {
    refreshInFlight = null
  })
  return refreshInFlight
}

// ---------- 重试 ----------
const MAX_RETRIES = 3
const isTransient = (status: number) => status >= 500

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

async function fetchOnce(url: string, init: RequestInit): Promise<Response> {
  try {
    return await fetch(url, init)
  } catch (err) {
    // fetch 只在"连不上"时抛 TypeError；离线提示按浏览器在线状态细化
    if (!navigator.onLine) {
      throw new ApiError('OFFLINE', '网络连接已断开，请检查网络后重试', 0)
    }
    throw new ApiError('OFFLINE', '无法连接服务器，请检查网络后重试', 0)
  }
}

/** 解析后端统一错误结构 { code, message, requestId } */
async function toApiError(resp: Response): Promise<ApiError> {
  let code = `HTTP_${resp.status}`
  let message = '请求失败'
  let requestId: string | undefined
  try {
    const data = await resp.json()
    if (data && typeof data === 'object') {
      code = data.code ?? code
      message = data.message ?? message
      requestId = data.requestId
    }
  } catch {
    // 响应体不是 JSON（如网关层错误页）：保留默认码与文案
  }
  return new ApiError(code, message, resp.status, requestId)
}

export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { method = 'GET', body, formData, auth = true, signal } = options
  const headers: Record<string, string> = {}

  if (body !== undefined) headers['Content-Type'] = 'application/json'
  const token = hooks.getAccessToken()
  if (auth && token) headers['Authorization'] = `Bearer ${token}`

  const init: RequestInit = {
    method,
    headers,
    credentials: 'include', // 携带 HttpOnly 刷新 Cookie
    signal,
  }
  if (formData !== undefined) init.body = formData
  else if (body !== undefined) init.body = JSON.stringify(body)

  const url = `${BASE_URL}${path}`
  let lastError: ApiError | null = null

  // 5xx / 网络故障：最多重试 3 次（退避 500ms → 1s → 2s）
  for (let attempt = 0; attempt <= MAX_RETRIES; attempt++) {
    let resp: Response
    try {
      resp = await fetchOnce(url, init)
    } catch (err) {
      lastError = err as ApiError
      if (attempt < MAX_RETRIES) {
        await sleep(500 * 2 ** attempt)
        continue
      }
      throw lastError
    }

    if (resp.ok) {
      if (resp.status === 204) return undefined as T
      return (await resp.json()) as T
    }

    if (resp.status === 401 && auth) {
      // 单飞刷新后重放原请求一次；再 401 才算真失效
      try {
        await refreshSingleFlight()
      } catch {
        hooks.onAuthLost()
        throw await toApiError(resp)
      }
      headers['Authorization'] = `Bearer ${hooks.getAccessToken() ?? ''}`
      const replay = await fetch(url, { ...init, headers })
      if (replay.ok) {
        if (replay.status === 204) return undefined as T
        return (await replay.json()) as T
      }
      throw await toApiError(replay)
    }

    if (isTransient(resp.status) && attempt < MAX_RETRIES) {
      await sleep(500 * 2 ** attempt)
      continue
    }
    throw await toApiError(resp)
  }
  throw lastError ?? new ApiError('INTERNAL_ERROR', '请求失败', 500)
}

/** SSE 等流式场景需要原始 Response（chat.ts 自行解析事件流） */
export async function requestRaw(path: string, options: RequestOptions = {}): Promise<Response> {
  const { method = 'POST', body, auth = true, signal } = options
  const headers: Record<string, string> = { Accept: 'text/event-stream' }
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  const token = hooks.getAccessToken()
  if (auth && token) headers['Authorization'] = `Bearer ${token}`

  let resp: Response
  try {
    resp = await fetch(`${BASE_URL}${path}`, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: 'include',
      signal,
    })
  } catch {
    throw new ApiError('OFFLINE', '无法连接服务器，请检查网络后重试', 0)
  }

  // 流式请求的鉴权失败发生在响应头阶段，同样走刷新重试
  if (resp.status === 401 && auth) {
    try {
      await refreshSingleFlight()
    } catch {
      hooks.onAuthLost()
      throw await toApiError(resp)
    }
    headers['Authorization'] = `Bearer ${hooks.getAccessToken() ?? ''}`
    resp = await fetch(`${BASE_URL}${path}`, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: 'include',
      signal,
    })
  }
  if (!resp.ok) throw await toApiError(resp)
  return resp
}

export const apiBaseUrl = BASE_URL
