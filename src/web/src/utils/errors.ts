/**
 * 统一错误类型与文案映射。
 * 后端错误响应结构：{ code, message, requestId, details? }（见 src/app/errors.py）。
 * code 是 API 契约，前端靠它做程序化判断；展示给用户的一律走翻译表，
 * 不把 ERR_XXX 这种机器码直接甩给用户。
 */

export class ApiError extends Error {
  code: string
  status: number
  requestId?: string

  constructor(code: string, message: string, status: number, requestId?: string) {
    super(message)
    this.name = 'ApiError'
    this.code = code
    this.status = status
    this.requestId = requestId
  }
}

const MESSAGES: Record<string, string> = {
  BAD_REQUEST: '请求参数有误，请检查后重试',
  UNAUTHORIZED: '登录已失效，请重新登录',
  FORBIDDEN: '没有权限执行此操作',
  NOT_FOUND: '资源不存在，可能已被删除',
  CONFLICT: '内容重复或状态冲突',
  RATE_LIMITED: '操作太频繁或今日额度已用完，请稍后再试',
  MODEL_CALL_FAILED: '模型服务暂时不可用，请稍后重试',
  VALIDATION_ERROR: '请求参数校验失败',
  INTERNAL_ERROR: '服务器开小差了，请稍后重试',
  OFFLINE: '网络连接失败，请检查网络后重试',
}

/**
 * 错误文案规则：后端 message 本就面向用户、安全可回显（Stage 3 错误契约），
 * 直接透传展示——错误映射表只在 message 缺失时兜底。
 * 这样"用户名或密码错误"这类后端差异化文案不会被本地翻译表覆盖。
 */
export function friendlyMessage(err: unknown): string {
  if (err instanceof ApiError) {
    return err.message || MESSAGES[err.code] || '操作失败，请稍后重试'
  }
  return '操作失败，请稍后重试'
}
